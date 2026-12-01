"""Offline M15/H1 pullback experiment; no live changes or parameter search."""
import argparse
import bisect
import json
import math
import random
import statistics as st
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from m15_strategy_discovery import sha, START, SPLIT, END, POINT
from session_strategy_discovery_v3 import load
from higher_timeframe_discovery_v31 import aggregate, classify_gap, build_events
from exit_laboratory_v32 import replay, brief, geometry, quote, ts, CONFIGS

def ready_events(minutes):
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
            atr=statistics.mean(tr)
            if atr<=0:continue
            fast=statistics.mean(list(hist)[-20:]);slow=statistics.mean(hist)
            mid=statistics.mean(x[5] for x in eh)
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
            day=datetime.fromtimestamp(end,timezone.utc).date()
            if day in used:continue
            used.add(day)
            if end not in minute_times:counts["missing_entry_minute"]+=1;continue
            counts["eligible_signals"]+=1
            # Separate ATR by family, since entry timeframes differ.
            events.setdefault(family,{})[end]=(atr,{family:(side,low if side==1 else high)})
        diag["families"][family]=dict(counts)
    return events,diag,controls



def outcome(minutes,times,t,event,contract,stress,end):
    i=bisect.bisect_left(times,t)
    if i>=len(times) or times[i]!=t or t+14400>=ts(end):return None
    g=geometry(minutes[i],event,contract,stress)
    if g is None:return None
    entry,dist,per,_=g
    pv,_,_,_,slip,comm=contract
    side=event[1];stop=entry-side*dist;target=entry+side*2*dist;best=entry;last=t-60
    for j in range(i,len(minutes)):
        row=minutes[j];tm=row[0]
        if tm>=ts(end):return None
        op,h,l,c=quote(row,side,stress)
        if tm-last!=60:ex=op;reason="gap"
        elif tm>=t+14400:ex=op;reason="time"
        elif (l<=stop if side>0 else h>=stop):ex=min(op,stop) if side>0 else max(op,stop);reason="stop"
        elif (h>=target if side>0 else l<=target):ex=target;reason="target"
        else:
            best=max(best,c) if side>0 else min(best,c)
            if side*(best-entry)>=dist:
                be=entry+side*(slip*POINT*stress+comm*stress/pv*POINT)
                stop=max(stop,be) if side>0 else min(stop,be)
            last=tm;continue
        pnl=side*(ex-side*slip*POINT*stress-entry)/POINT*pv-comm*stress
        return dict(r=pnl/per,reason=reason,minimum_balance=contract[1]*per/.01)
    return None

def ci(rows,seed):
    # Resample UTC signal days; preserves within-day dependence only.
    days=defaultdict(list)
    for t,v in rows:days[t//86400].append(v)
    blocks=list(days.values())
    if len(blocks)<2:return None
    rng=random.Random(seed);vals=[]
    for _ in range(5000):
        sampled=[rng.choice(blocks) for _ in blocks]
        vals.append(sum(map(sum,sampled))/sum(map(len,sampled)))
    vals.sort()
    # Bonferroni across 3 periods x 3 costs x 2 endpoints.
    alpha=.05/18
    return [vals[int(len(vals)*alpha/2)],vals[min(len(vals)-1,int(len(vals)*(1-alpha/2)))]]

def match_key(t,side):
    d=datetime.fromtimestamp(t,timezone.utc)
    return d.year,d.month,d.hour,side

def analyze(minutes,times,events,controls,contract,start,end,stress):
    index={t:i for i,t in enumerate(times)}
    pools=defaultdict(list)
    for t,atr,side,level in controls:
        if not ts(start)<=t<ts(end) or t in events:continue
        pools[match_key(t,side)].append((t,atr,side,level))
    paired=[];actual=[];capital=[];missing=Counter();rng=random.Random(813)
    for t,event in sorted(events.items()):
        if not ts(start)<=t<ts(end):continue
        x=outcome(minutes,times,t,event,contract,stress,end)
        if x is None:missing["invalid_or_unclosed_signal"]+=1;continue
        actual.append((t,x["r"]));capital.append(x["minimum_balance"])
        g=geometry(minutes[index[t]],event,contract,stress)
        # Match month, UTC hour, trend direction and ATR within 25%.
        candidates=[q for q in pools.get(match_key(t,event[1]),[]) if q[0]//86400!=t//86400 and .75<=q[1]/event[0]<=1.25]
        rng.shuffle(candidates);values=[]
        for ct,ca,cs,cl in candidates:
            # Transfer signal stop distance in ATR units; control has no pullback requirement.
            row=minutes[index[ct]]
            entry=row[1]+(row[5]*POINT*stress if cs==1 else 0)+cs*contract[4]*POINT*stress
            distance=g[1]/event[0]*ca
            level=entry-cs*(distance-.25*ca)
            y=outcome(minutes,times,ct,(ca,cs,level),contract,stress,end)
            if y is not None:values.append(y["r"])
            if len(values)==20:break
        if not values:missing["no_control"]+=1;continue
        paired.append((t,x["r"]-st.mean(values),x["r"],st.mean(values),len(values)))
    return dict(signal_count=len(actual),mean_signal_r=st.mean(v for _,v in actual) if actual else None,
        signal_ci=ci(actual,11),matched_count=len(paired),mean_matched_signal_r=st.mean(x[2] for x in paired) if paired else None,
        mean_control_r=st.mean(x[3] for x in paired) if paired else None,
        mean_excess_r=st.mean(x[1] for x in paired) if paired else None,
        excess_ci=ci([(x[0],x[1]) for x in paired],12),matched_pairs=paired,
        minimum_balance_median=st.median(capital) if capital else None,
        feasible_at_1000=sum(x<=1000 for x in capital),missing=dict(missing))

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("csv");p.add_argument("output")
    for n in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+n,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True);a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    _,minutes=load(a.csv);times=[m[0] for m in minutes]
    e,diag,controls=ready_events(minutes);family="m15_h1_pullback"
    original,_=build_events(minutes)
    if e.get(family,{})!=original.get(family,{}):raise ValueError("Frozen signal parity failed")
    events={t:(atr,*sig[family]) for t,(atr,sig) in e.get(family,{}).items()}
    report=dict(status="EXPLORATORY_ONLY",decision="NO_LIVE_AUTHORIZATION",signal_parity=True,
        hashes=dict(csv=sha(a.csv),script=sha(__file__),dependencies={n:sha(Path(__file__).with_name(n)) for n in ("m15_strategy_discovery.py","session_strategy_discovery_v3.py","higher_timeframe_discovery_v31.py","exit_laboratory_v32.py")}),contract=contract,diagnostics=diag,results={})
    for start,end in ((START,SPLIT),(SPLIT,"2026-07-01"),("2026-07-01",END)):
        print(start,end,flush=True);result={}
        for stress in (0.,1.,1.5):
            print("Cost multiplier",stress,flush=True)
            result[str(stress)]=analyze(minutes,times,events,controls,contract,start,end,stress)
            if stress:
                result[str(stress)]["account_replay"]=brief(replay(minutes,times,events,start,end,contract,stress,CONFIGS["hold4_be"]))
        report["results"][start]=result
    report["limitations"]=["Previously viewed periods; no independent holdout or parameter tuning",
        "Controls sampled without replacement within each signal, may recur across signals; independent overlapping trades, not portfolio returns",
        "Matched UTC month/hour, H1 direction, ATR within 25%, transferred stop geometry; not matched on all confounders",
        "Bootstrap conditional on sampled controls; UTC day blocks do not account for longer dependence or repeated controls; intervals exploratory",
        "Zero-cost replay changes fill geometry and possibly eligibility, not pure cost subtraction",
        "Gap handling and minute OHLC inherited from V3.2; schedule proxy, actual MT5 fills, margin, swap and account denomination not independently verified",
        "No December data or live changes"]
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    (out/"trend-pullback-v1.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(report["decision"],flush=True)
if __name__=="__main__":main()
