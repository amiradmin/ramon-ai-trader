"""Offline higher timeframe screen. No live execution or database writes."""
import argparse
import json
import math
import statistics
import subprocess
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from session_strategy_discovery_v3 import load, metrics
from m15_strategy_discovery import sha, START, SPLIT, END, BALANCE, POINT

FAMILIES={"m15_h1_pullback":(900,3600),"m30_h4_pullback":(1800,14400),
          "h1_h4_continuation":(3600,14400),"h1_d1_pullback":(3600,86400)}
BROKER=ZoneInfo("Europe/Helsinki")

def session_closed(t):
    # Provisional schedule from repository defaults, broker local time.
    d=datetime.fromtimestamp(t,timezone.utc).astimezone(BROKER)
    wd=d.weekday(); minute=d.hour*60+d.minute
    if wd>=5:return True
    return minute< (66 if wd==0 else 62) or minute>=1439

def classify_gap(a,b):
    if b<=a:raise ValueError("Nonmonotonic gap")
    return "scheduled_proxy" if all(session_closed(t) for t in range(a+60,b,60)) else "unexpected"

def aggregate(minutes,period):
    """Complete intraday buckets in UTC; daily bars use broker calendar."""
    out=[];buf=[];key=None
    def k(t):
        return datetime.fromtimestamp(t,timezone.utc).astimezone(BROKER).date() if period==86400 else t//period
    def emit(rows):
        if not rows:return
        t=rows[0][0];last=rows[-1][0]
        if period==86400:
            # Daily bucket must have all provisionally scheduled open minutes;
            # ignore extra minutes outside the schedule, not missing open minutes.
            d=datetime.fromtimestamp(t,timezone.utc).astimezone(BROKER)
            start=int(d.replace(hour=0,minute=0,second=0).timestamp())
            end=int((d.replace(hour=0,minute=0,second=0)+timedelta(days=1)).timestamp())
            expected={x for x in range(start,end,60) if not session_closed(x)}
            if not expected or not expected.issubset({r[0] for r in rows}):return
        else:
            start=(t//period)*period;end=start+period
            if len(rows)!=period//60 or t!=start or last!=end-60:return
        out.append((start,end,rows[0][1],max(r[2] for r in rows),min(r[3] for r in rows),rows[-1][4],t,last))
    for row in minutes:
        new=k(row[0])
        if key is not None and new!=key:emit(buf);buf=[]
        key=new;buf.append(row)
    emit(buf)
    return out

def build_events(minutes):
    # Track unexpected *raw* M1 gaps. Missing partial aggregate buckets caused by
    # scheduled closure do not wipe higher-timeframe indicator history.
    gaps=[];gap_counts=defaultdict(int)
    for a,b in zip(minutes,minutes[1:]):
        if b[0]-a[0]>60:
            typ=classify_gap(a[0],b[0]);gap_counts[typ]+=1
            if typ=="unexpected":gaps.append(b[0])
    bars={p:aggregate(minutes,p) for p in (900,1800,3600,14400,86400)}
    events={};diag={"raw_gap_counts":dict(gap_counts),"complete_bars":{str(p):len(v) for p,v in bars.items()},"families":{}}
    minute_times={r[0] for r in minutes}
    for family,(ep,hp) in FAMILIES.items():
        h=bars[hp];hist=deque(maxlen=50);eh=deque(maxlen=20);tr=deque(maxlen=14)
        hi=gi=0;prev=None;used=set();counts=defaultdict(int)
        for row in bars[ep]:
            start,end,o,high,low,c,first,last=row
            # Reset on unexpected raw gaps before the current entry close.
            while gi<len(gaps) and gaps[gi]<end:
                gap=gaps[gi];hist.clear();eh.clear();tr.clear();prev=None
                while hi<len(h) and h[hi][0]<gap:hi+=1
                gi+=1;counts["unexpected_gap_reset"]+=1
            while hi<len(h) and h[hi][1]<=end:
                hist.append(h[hi][5]);hi+=1
            if prev is not None and start!=prev[1]:eh.clear();tr.clear();prev=None
            prior=prev[5] if prev else c
            tr.append(max(high-low,abs(high-prior),abs(low-prior)))
            eh.append(row);prev=row
            if len(hist)<50:counts["higher_warmup"]+=1;continue
            if len(eh)<20 or len(tr)<14:counts["entry_warmup"]+=1;continue
            counts["ready_bars"]+=1
            atr=statistics.mean(tr)
            if atr<=0:continue
            fast=statistics.mean(list(hist)[-20:]);slow=statistics.mean(hist)
            mid=statistics.mean(x[5] for x in eh)
            side=0
            if family=="h1_h4_continuation":
                prior_rows=list(eh)[:-1]
                if fast>slow and c>max(x[3] for x in prior_rows):side=1
                elif fast<slow and c<min(x[4] for x in prior_rows):side=-1
            else:
                if fast>slow and low<=mid<c and c>o:side=1
                elif fast<slow and high>=mid>c and c<o:side=-1
            if not side:continue
            counts["raw_signals"]+=1
            day=datetime.fromtimestamp(end,timezone.utc).date()
            if day in used:continue
            used.add(day)
            if end not in minute_times:counts["missing_entry_minute"]+=1;continue
            counts["eligible_signals"]+=1
            # Separate ATR by family, since entry timeframes differ.
            events.setdefault(family,{})[end]=(atr,{family:(side,low if side==1 else high)})
        diag["families"][family]=dict(counts)
    return events,diag

def replay(minutes,events,family,start,end,contract,stress,stop_mode,unit_risk=False):
    pv,minimum,step,maximum,slip,commission=contract
    balance=peak=BALANCE;dd=0.;trades=[];reject=defaultdict(int);p=None
    end_ts=int(datetime.fromisoformat(end).replace(tzinfo=timezone.utc).timestamp())
    start_ts=int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    for t,o,h,l,c,sp in minutes:
        if t<start_ts:continue
        if t>=end_ts:break
        atr,sig=events.get(t,(0,{}));event=sig.get(family);side=event[0] if event else None
        if side and p is not None:reject["position_busy"]+=1
        if p is None and side:
            if t+7200>=end_ts:reject["end_boundary"]+=1
            else:
                entry=o+(sp*POINT*stress if side==1 else 0)+side*slip*POINT*stress
                dist=1.5*atr if stop_mode=="atr" else side*(entry-event[1])+.25*atr
                if dist<=0 or (stop_mode=="structural" and not .5*atr<=dist<=3.5*atr):
                    reject["structural_distance"]+=1
                    continue
                per=(dist/POINT+slip*stress)*pv+commission*stress
                lot=min(maximum,max(minimum,math.floor(balance*.005/per/step+1e-10)*step))
                risk=lot*per
                if unit_risk:
                    lot=1./per; risk=1.
                if not unit_risk and (balance<=0 or risk>balance*.01+1e-8):reject["minimum_lot_exceeds_risk"]+=1
                else:p=dict(side=side,entry=entry,stop=entry-side*dist,target=entry+side*2*dist,opened=t,last=t-60,volume=lot,risk=risk,bid=o)
        if p is None:continue
        s=p["side"];offset=sp*POINT*stress if s<0 else 0
        op,hi,lo,cl=(x+offset for x in (o,h,l,c))
        exit=None;reason=None
        if t-p["last"]!=60:exit=op;reason="gap"
        elif t>=p["opened"]+7200:exit=op;reason="time"
        elif (lo<=p["stop"] if s>0 else hi>=p["stop"]):exit=min(op,p["stop"]) if s>0 else max(op,p["stop"]);reason="stop"
        elif (hi>=p["target"] if s>0 else lo<=p["target"]):exit=p["target"];reason="target"
        mark=(cl if exit is None else exit)-s*slip*POINT*stress
        pnl=s*(mark-p["entry"])/POINT*pv*p["volume"]-commission*stress*p["volume"]
        eq=balance+pnl;peak=max(peak,eq);dd=max(dd,(peak-eq)/peak)
        p["last"]=t
        if exit is not None:
            gross=s*(exit-offset-p["bid"])/POINT
            trades.append(dict(opened=p["opened"],closed=t,pnl=pnl,r=pnl/p["risk"],reason=reason,volume=p["volume"],gross_points=gross,net_points=pnl/(pv*p["volume"])))
            balance=eq;p=None
        if balance<=0:break
    return trades,dd,reject,p is not None



def run_metrics(run,start,end):
    result=metrics(run,start,end)
    result["exit_reasons"]=dict(__import__("collections").Counter(t["reason"] for t in run[0]))
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv");p.add_argument("output")
    for arg in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+arg,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True)
    a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    _,minutes=load(a.csv)
    dev=[r for r in minutes if r[0]<int(datetime.fromisoformat(SPLIT).replace(tzinfo=timezone.utc).timestamp())]
    events,diag=build_events(dev)
    results={}
    for family in FAMILIES:
        for stop in ("atr","structural"):
            key=family+"__"+stop
            results[key]={}
            for stress in (1.,1.5):
                print(key,stress,flush=True)
                args=(dev,events.get(family,{}),family,START,SPLIT,contract,stress,stop)
                run=replay(*args)
                if run!=replay(*args):raise ValueError("Nondeterministic replay")
                actual=run_metrics(run,START,SPLIT)
                normalized=replay(*args,unit_risk=True)
                actual["fractional_unit_risk_diagnostic"]={"trades":len(normalized[0]),"mean_net_r":statistics.mean(t["r"] for t in normalized[0]) if normalized[0] else None,"net_r_ci95":run_metrics(normalized,START,SPLIT)["net_r_ci95"],"not_broker_executable":True}
                results[key][str(stress)]=actual
    eligible=[k for k,v in results.items() if all(x["screen_pass"] for x in v.values())]
    candidate=max(eligible,key=lambda k:results[k]["1.5"]["net_r_per_trade"]) if eligible else None
    evaluation={}
    if candidate:
        f,stop=candidate.split("__")
        all_events,_=build_events(minutes)
        for stress in (1.,1.5):
            evaluation[str(stress)]=run_metrics(replay(minutes,all_events.get(f,{}),f,SPLIT,END,contract,stress,stop),SPLIT,END)
    report=dict(status="EXPLORATORY_ONLY",revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),hashes=dict(csv=sha(a.csv),script=sha(__file__)),contract=contract,development_diagnostics=diag,development=results,candidate=candidate,historical_evaluation=evaluation,decision="NO_CANDIDATE" if not candidate else "EXPLORATORY_PASS" if all(x["screen_pass"] for x in evaluation.values()) else "REJECTED",limitations=["Provisional broker schedule from repository defaults, not independently verified; unexpected gaps reset higher trend","Higher-timeframe SMA20/50, entry SMA20, fixed 2R and two-hour exit for every entry timeframe","Daily complete-bar coverage may be restrictive; diagnostics show readiness","Eight exploratory configurations, fixed chronological split not rolling walk-forward; no multiple-testing adjustment","Fractional unit risk removes lot constraints but not modeled exits/costs, not executable","M1 OHLC, spread proxy, no swap or margin model, currency units unverified","No December or live changes"])
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    (out/"higher-timeframe-v31.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(report["decision"],flush=True)

if __name__=="__main__":main()
