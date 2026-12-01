"""Offline Asia pullback V2. No live order creation."""
import argparse
import json
import math
import statistics as st
from collections import defaultdict, deque, Counter
from datetime import datetime, timezone
from pathlib import Path
from m15_strategy_discovery import sha, START, SPLIT, END
from session_strategy_discovery_v3 import load
from higher_timeframe_discovery_v31 import aggregate, classify_gap
from trend_pullback_laboratory_v1 import ready_events, analyze
from exit_laboratory_v32 import replay, brief, CONFIGS

def session_events(minutes, start_hour, end_hour):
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
    controls=[]
    for family,(ep,hp) in {'m15_h1_pullback':(900,3600)}.items():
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
            atr=st.mean(tr)
            if atr<=0:continue
            fast=st.mean(list(hist)[-20:]);slow=st.mean(hist)
            mid=st.mean(x[5] for x in eh)
            side=0
            if end in minute_times and fast!=slow:
                controls.append((end,atr,1 if fast>slow else -1,low if fast>slow else high))
            if family=="h1_h4_continuation":
                prior_rows=list(eh)[:-1]
                if fast>slow and c>max(x[3] for x in prior_rows):side=1
                elif fast<slow and c<min(x[4] for x in prior_rows):side=-1
            else:
                if fast>slow and low<=mid<c and c>o:side=1
                elif fast<slow and high>=mid>c and c<o:side=-1
            if not side:continue
            counts["raw_signals"]+=1
            hour=datetime.fromtimestamp(end,timezone.utc).hour
            if not start_hour<=hour<end_hour:continue
            day=datetime.fromtimestamp(end,timezone.utc).date()
            if day in used:continue
            used.add(day)
            if end not in minute_times:counts["missing_entry_minute"]+=1;continue
            counts["eligible_signals"]+=1
            # Separate ATR by family, since entry timeframes differ.
            events.setdefault(family,{})[end]=(atr,{family:(side,low if side==1 else high)})
        diag["families"][family]=dict(counts)
    return events,diag,controls





def report_run(run,events):
    trades=run[0]
    out=brief(run)
    months=defaultdict(float);directions=defaultdict(list)
    for t in trades:
        months[datetime.fromtimestamp(t["closed"],timezone.utc).strftime("%Y-%m")]+=t["pnl"]
        directions["buy" if events[t["opened"]][1]==1 else "sell"].append(t)
    out["monthly_realized_pnl"]=dict(sorted(months.items()))
    out["direction"]={k:{"trades":len(v),"net_account_units":sum(x["pnl"] for x in v),"mean_r":st.mean(x["r"] for x in v)} for k,v in directions.items()}
    out["entry_signals"]=len(trades)+sum(run[2].values())
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv");p.add_argument("output")
    for n in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+n,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True);a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    _,minutes=load(a.csv);times=[m[0] for m in minutes];family="m15_h1_pullback"
    original,_,_=ready_events(minutes)
    result={};baseline=None
    for label,lo,hi in (("all_sessions",0,24),("asia",0,6),("morning",6,12)):
        print("Building",label,flush=True)
        e,diag,controls=session_events(minutes,lo,hi)
        if label=="all_sessions" and e!=original:raise ValueError("V1 signal parity failed")
        events={t:(atr,*sig[family]) for t,(atr,sig) in e.get(family,{}).items()}
        controls=[q for q in controls if lo<=datetime.fromtimestamp(q[0],timezone.utc).hour<hi]
        if not all(lo<=datetime.fromtimestamp(t,timezone.utc).hour<hi for t in events):raise ValueError("Session violation")
        if len({t//86400 for t in events})!=len(events):raise ValueError("Daily signal limit violated")
        item={"diagnostics":diag,"periods":{}}
        for start,end in ((START,SPLIT),(SPLIT,"2026-07-01"),("2026-07-01",END)):
            print(label,start,end,flush=True)
            period={}
            for stress in (1.,1.5):
                run=replay(minutes,times,events,start,end,contract,stress,CONFIGS["hold4_be"])
                account=report_run(run,events)
                if label=="all_sessions":
                    old={t:(atr,*sig[family]) for t,(atr,sig) in original.get(family,{}).items()}
                    if run!=replay(minutes,times,old,start,end,contract,stress,CONFIGS["hold4_be"]):raise ValueError("V1 replay parity failed")
                diagnostic=analyze(minutes,times,events,controls,contract,start,end,stress)
                diagnostic.pop("matched_pairs",None)
                period[str(stress)]={"account":account,"fractional":diagnostic}
            item["periods"][start]=period
        result[label]=item
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    report={"decision":"EXPLORATORY_ONLY_NO_LIVE_AUTHORIZATION","signal_and_replay_parity":True,"csv_sha":sha(a.csv),"script_sha":sha(__file__),"contract":contract,"results":result,"limitations":["Session restriction applied before first signal per UTC day; missing entry minute consumes daily allowance as in V1","Fixed UTC windows; exits may occur outside entry window","Previously examined historical data; no independent holdout","Fractional intervals inherited from V1 and not adjusted across session variants; descriptive only","Monthly output lists months with realized exits only; no continuous equity across period resets","Provisional gap rules, modeled costs, no broker fill validation, margin or swaps","No live execution or December data"]}
    (out/"trend-pullback-asia-v2.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(report["decision"],flush=True)
if __name__=="__main__":main()
