"""Offline five-hypothesis screen; no live orders or database writes."""
import argparse
import csv
import json
import math
import statistics
import subprocess
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from m15_strategy_discovery import sha, FROZEN_HASH, HEADER, server_to_utc, START, SPLIT, END, BALANCE, POINT, date, summarize

FAMILIES=("asian_range_breakout","london_liquidity_sweep","h1_trend_pullback","previous_day_reversal","cross_session_momentum")
LONDON=ZoneInfo("Europe/London")
NY=ZoneInfo("America/New_York")

def load(path):
    if sha(path) != FROZEN_HASH:
        raise ValueError("Only frozen pre-December export is permitted")
    groups = []
    minutes = []
    current = []
    prev = None
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, delimiter="\t")
        if next(reader) != HEADER:
            raise ValueError("Unexpected export header")
        for r in reader:
            t = int(server_to_utc(datetime.strptime(r[0]+" "+r[1], "%Y.%m.%d %H:%M:%S")).timestamp())
            if prev is not None and t <= prev:
                raise ValueError("Nonmonotonic input")
            prev = t
            o,h,l,c = map(float,r[2:6])
            spread = float(r[8])
            if not all(map(math.isfinite,(o,h,l,c,spread))) or min(o,h,l,c)<=0 or h<max(o,l,c) or l>min(o,h,c) or spread<0 or t%60:
                raise ValueError("Invalid minute")
            if current and current[0][0]//900 != t//900:
                if len(current)==15 and current[0][0]%900==0 and current[-1][0]-current[0][0]==840:
                    groups.append(current)
                current=[]
            current.append((t,o,h,l,c,spread))
            minutes.append((t,o,h,l,c,spread))
        if len(current)==15 and current[0][0]%900==0 and current[-1][0]-current[0][0]==840:
            groups.append(current)
    return groups, minutes



def signals(groups):
    """Emit signals only at completed bar close. All five definitions fixed."""
    out={}; days=defaultdict(list); asian=defaultdict(list); london=defaultdict(list)
    history=deque(maxlen=50); tr=deque(maxlen=14)
    hour_parts=[]; hour_closes=deque(maxlen=50); last_hour=None
    previous=None; used=set()
    for g in groups:
        t,o=g[0][:2]; h=max(x[2] for x in g); l=min(x[3] for x in g); c=g[-1][4]
        utc=datetime.fromtimestamp(t,timezone.utc); day=utc.date(); local=utc.astimezone(LONDON); ny=utc.astimezone(NY)
        if previous and t-previous[0]!=900: history.clear();tr.clear();hour_parts=[]
        prev=history[-1][4] if history else c
        tr.append(max(h-l,abs(h-prev),abs(l-prev)))
        atr=statistics.mean(tr)
        # H1 uses only four fully closed contiguous M15 components.
        if t%3600==0:hour_parts=[]
        hour_parts.append((t,c))
        if t%3600==2700:
            if len(hour_parts)==4 and hour_parts[0][0]==t-2700:
                if last_hour is not None and t-last_hour!=3600:hour_closes.clear()
                hour_closes.append(c);last_hour=t
            hour_parts=[]
        sig={}
        def add(f,side):
            key=(day,f)
            if key not in used: sig[f]=side;used.add(key)
        if len(tr)==14 and atr>0 and history and previous:
            # Asian range is fixed 00:00–06:00 UTC, all 24 bars required.
            a=asian[day]
            if len(a)==24 and [x[0] for x in a]==[int(utc.replace(hour=0,minute=0,second=0).timestamp())+900*i for i in range(24)] and 8<=local.hour<11:
                hi=max(x[2] for x in a);lo=min(x[3] for x in a)
                if previous[4]<=hi+.1*atr<c:add(FAMILIES[0],1)
                elif previous[4]>=lo-.1*atr>c:add(FAMILIES[0],-1)
                if l<lo-.1*atr and c>lo and h<=hi:add(FAMILIES[1],1)
                elif h>hi+.1*atr and c<hi and l>=lo:add(FAMILIES[1],-1)
            if len(hour_closes)==50 and last_hour is not None and t-last_hour<3600 and len(history)>=20:
                avg20=statistics.mean(list(hour_closes)[-20:]);avg50=statistics.mean(hour_closes)
                mid=statistics.mean([x[4] for x in list(history)[-19:]]+[c])
                if avg20>avg50 and l<=mid<c and c>o:add(FAMILIES[2],1)
                elif avg20<avg50 and h>=mid>c and c<o:add(FAMILIES[2],-1)
            # Previous observed UTC weekday, excluding short/partial days.
            pd=day-timedelta(days=1)
            while pd.weekday()>=5:pd-=timedelta(days=1)
            p=days.get(pd,[])
            if len(p)>=88 and 7<=local.hour<16:
                hi=max(x[2] for x in p);lo=min(x[3] for x in p)
                if l<lo-.1*atr and c>lo and h<=hi:add(FAMILIES[3],1)
                elif h>hi+.1*atr and c<hi and l>=lo:add(FAMILIES[3],-1)
            # London 08:00–11:00 local, first NY 08:00–09:00 local.
            ld=london[day]
            if len(ld)==12 and ny.hour==8 and ny.minute==0 and local.hour>=11:
                move=ld[-1][4]-ld[0][1]
                if move>=atr and c>o:add(FAMILIES[4],1)
                elif move<=-atr and c<o:add(FAMILIES[4],-1)
        if sig:out[t+900]=(atr,sig)
        bar=(t,o,h,l,c)
        days[day].append(bar)
        if utc.hour<6:asian[day].append(bar)
        if 8<=local.hour<11:london[day].append(bar)
        history.append(bar);previous=bar
    return out

def replay(minutes,events,family,start,end,contract,stress):
    pv,minimum,step,maximum,slip,commission=contract
    balance=peak=BALANCE;dd=0.;trades=[];reject=defaultdict(int);p=None
    end_ts=int(datetime.fromisoformat(end).replace(tzinfo=timezone.utc).timestamp())
    start_ts=int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    for t,o,h,l,c,sp in minutes:
        if t<start_ts:continue
        if t>=end_ts:break
        atr,sig=events.get(t,(0,{}));side=sig.get(family)
        if side and p is not None:reject["position_busy"]+=1
        if p is None and side:
            if t+7200>=end_ts:reject["end_boundary"]+=1
            else:
                entry=o+(sp*POINT*stress if side==1 else 0)+side*slip*POINT*stress
                dist=1.5*atr;per=(dist/POINT+slip*stress)*pv+commission*stress
                lot=min(maximum,max(minimum,math.floor(balance*.005/per/step+1e-10)*step))
                risk=lot*per
                if balance<=0 or risk>balance*.01+1e-8:reject["minimum_lot_exceeds_risk"]+=1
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

def metrics(run,start,end):
    m=summarize(run,start,end)
    if end.endswith("-01"):m["monthly"].pop(end[:7],None)
    m["average_monthly"]=m["net_account_units"]/len(m["monthly"])
    m["gross_points"]=sum(t["gross_points"] for t in run[0])
    m["net_points"]=sum(t["net_points"] for t in run[0])
    return m

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv");p.add_argument("output")
    for arg in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+arg,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True)
    a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    groups,minutes=load(a.csv);events=signals(groups)
    results={}
    for f in FAMILIES:
        print("Development:",f,flush=True)
        results[f]={}
        for stress in (1.,1.5):
            args=(minutes,events,f,START,SPLIT,contract,stress)
            run=replay(*args)
            if run!=replay(*args):raise ValueError("Nondeterministic")
            results[f][str(stress)]=metrics(run,START,SPLIT)
    eligible=[f for f in FAMILIES if all(x["screen_pass"] for x in results[f].values())]
    candidate=max(eligible,key=lambda f:results[f]["1.5"]["net_r_per_trade"]) if eligible else None
    evaluation={}
    if candidate:
        for stress in (1.,1.5):
            evaluation[str(stress)]=metrics(replay(minutes,events,candidate,SPLIT,END,contract,stress),SPLIT,END)
    report=dict(status="EXPLORATORY_ONLY",revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        hashes=dict(csv=sha(a.csv),script=sha(__file__)),contract=contract,development=results,candidate=candidate,historical_evaluation=evaluation,
        decision="NO_CANDIDATE" if not candidate else "EXPLORATORY_PASS" if all(x["screen_pass"] for x in evaluation.values()) else "REJECTED",
        limitations=["Fixed chronological development/evaluation split, not rolling walk-forward; historical windows previously viewed","Session definitions are hypotheses, London/NY use IANA DST; Asian range UTC fixed","One signal per UTC day per family; H1 warmup resets on gaps and may be restrictive","M1 OHLC spread proxies; no swaps or margin model; account units unverified","Minute close drawdown, stop-first ambiguous bars, gaps may exceed risk ceiling","No December data or live changes; gross points are modeled attribution, not zero-cost replay"])
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    (out/"session-discovery-v3.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(report["decision"],flush=True)

if __name__=="__main__":main()
