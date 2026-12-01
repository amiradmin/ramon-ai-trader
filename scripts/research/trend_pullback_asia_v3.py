"""Offline Asia V3: trend identification only; no live orders."""
import argparse
import json
import math
import statistics as st
import random
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from m15_strategy_discovery import sha, START, SPLIT, END
from session_strategy_discovery_v3 import load
from higher_timeframe_discovery_v31 import aggregate, classify_gap
from trend_pullback_asia_v2 import session_events, report_run
from exit_laboratory_v32 import replay, CONFIGS

VARIANTS=("sma_baseline","ema","sma_slope","ema_slope","sma_adx","h1_h4")
FAMILY="m15_h1_pullback"

class TrendState:
    def __init__(self):
        self.closes=deque(maxlen=50)
        self.ema20=self.ema50=None
        self.sma_slopes=deque(maxlen=4);self.ema_slopes=deque(maxlen=4)
        self.prev=None;self.dm=[];self.smooth=None;self.dxs=[];self.adx=None
    def add(self,row):
        _,_,o,h,l,c,_,_=row
        self.closes.append(c)
        # Standard SMA-seeded EMA, updated only on completed H1 bars.
        for n in (20,50):
            name="ema"+str(n);old=getattr(self,name)
            if old is not None:setattr(self,name,old+2/(n+1)*(c-old))
            elif len(self.closes)>=n:setattr(self,name,st.mean(list(self.closes)[-n:]))
        if len(self.closes)>=20:self.sma_slopes.append(st.mean(list(self.closes)[-20:]))
        if self.ema20 is not None:self.ema_slopes.append(self.ema20)
        if self.prev is not None:
            ph,pl,pc=self.prev;up=h-ph;dn=pl-l
            v=(max(h-l,abs(h-pc),abs(l-pc)),up if up>max(0,dn) else 0.,dn if dn>max(0,up) else 0.)
            if self.smooth is None:
                self.dm.append(v)
                if len(self.dm)==14:self.smooth=tuple(map(sum,zip(*self.dm)))
            else:self.smooth=tuple(a-a/14+b for a,b in zip(self.smooth,v))
            if self.smooth is not None:
                _,p,m=self.smooth;dx=100*abs(p-m)/(p+m) if p+m else 0.
                if self.adx is None:
                    self.dxs.append(dx)
                    if len(self.dxs)==14:self.adx=st.mean(self.dxs)
                else:self.adx=(13*self.adx+dx)/14
        self.prev=(h,l,c)

def variant_events(minutes, variant):
    start_hour,end_hour=0,6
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
        hi=gi=hi4=0;prev=None;used=set();counts=defaultdict(int)
        state=TrendState();h4=bars[14400];history4=deque(maxlen=50)
        for row in bars[ep]:
            start,end,o,high,low,c,first,last=row
            # Reset on unexpected raw gaps before the current entry close.
            while gi<len(gaps) and gaps[gi]<end:
                gap=gaps[gi];hist.clear();eh.clear();tr.clear();prev=None
                state=TrendState();history4.clear()
                while hi4<len(h4) and h4[hi4][0]<gap:hi4+=1
                while hi<len(h) and h[hi][0]<gap:hi+=1
                gi+=1;counts["unexpected_gap_reset"]+=1
            while hi<len(h) and h[hi][1]<=end:
                hist.append(h[hi][5]);state.add(h[hi]);hi+=1
            while hi4<len(h4) and h4[hi4][1]<=end:
                history4.append(h4[hi4][5]);hi4+=1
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
            if variant.startswith('ema'):
                fast,slow=state.ema20,state.ema50
            direction=1 if fast>slow else -1 if fast<slow else 0
            if variant.endswith('slope'):
                slopes=state.ema_slopes if variant.startswith('ema') else state.sma_slopes
                if len(slopes)<4 or direction*(slopes[-1]-slopes[0])<=0:direction=0
            if variant=='sma_adx' and (state.adx is None or state.adx<25):direction=0
            if variant=='h1_h4' and (len(history4)<50 or direction*(st.mean(list(history4)[-20:])-st.mean(history4))<=0):direction=0
            if not direction:counts['trend_filter_rejected']+=1;continue
            mid=st.mean(x[5] for x in eh)
            side=0
            if end in minute_times and fast!=slow:
                controls.append((end,atr,1 if fast>slow else -1,low if fast>slow else high))
            if family=="h1_h4_continuation":
                prior_rows=list(eh)[:-1]
                if direction==1 and c>max(x[3] for x in prior_rows):side=1
                elif direction==-1 and c<min(x[4] for x in prior_rows):side=-1
            else:
                if direction==1 and low<=mid<c and c>o:side=1
                elif direction==-1 and high>=mid>c and c<o:side=-1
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







def flatten(e):
    return {t:(atr,*sig[FAMILY]) for t,(atr,sig) in e.get(FAMILY,{}).items()}

def interval(trades):
    blocks=defaultdict(list)
    for t in trades:blocks[t["opened"]//86400//7].append(t["r"])
    b=[(sum(v),len(v)) for v in blocks.values()]
    if len(b)<2:return None
    rng=random.Random(9203);vals=[]
    for _ in range(10000):
        x=[rng.choice(b) for _ in b];vals.append(sum(v[0] for v in x)/sum(v[1] for v in x))
    vals.sort()
    # Nominal 95% familywise adjustment over 6 variants x 3 periods x 2 costs.
    a=.05/36/2
    return [vals[int(a*len(vals))],vals[min(len(vals)-1,int((1-a)*len(vals)))]]

def evaluate(minutes,times,e,start,end,contract):
    result={}
    for stress in (1.,1.5):
        run=replay(minutes,times,e,start,end,contract,stress,CONFIGS["hold4_be"])
        out=report_run(run,e);out["weekly_block_adjusted_ci"]=interval(run[0])
        pnl=sorted((t["pnl"] for t in run[0]),reverse=True)
        out["net_excluding_top5"]=sum(pnl[5:])
        out["active_exit_months"]=len(out["monthly_realized_pnl"])
        result[str(stress)]=out
    return result

def eligible(result):
    return all(x["trades"]>=100 and x["active_exit_months"]>=6 and
        x["profit_factor"] is not None and x["profit_factor"]>=1.3 and
        x["drawdown_pct"]<=10 and x["net_account_units"]>0 and
        x["net_excluding_top5"]>0 and not x["unclosed"] and
        x["weekly_block_adjusted_ci"] is not None and x["weekly_block_adjusted_ci"][0]>0
        for x in result.values())

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("csv");p.add_argument("output")
    for n in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+n,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True);a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    _,minutes=load(a.csv);times=[m[0] for m in minutes]
    old=flatten(session_events(minutes,0,6)[0])
    events={};results={}
    for name in VARIANTS:
        print("Building",name,flush=True)
        e,d,_=variant_events(minutes,name);e=flatten(e)
        if name=="sma_baseline" and e!=old:raise ValueError("Asia V2 signal parity failed")
        if any(not 0<=datetime.fromtimestamp(t,timezone.utc).hour<6 for t in e) or len({t//86400 for t in e})!=len(e):raise ValueError("Session or daily limit violated")
        events[name]=e
        results[name]={"diagnostics":d,"development":evaluate(minutes,times,e,START,SPLIT,contract)}
    candidates=[n for n in VARIANTS if eligible(results[n]["development"])]
    chosen=max(candidates,key=lambda n:results[n]["development"]["1.5"]["mean_net_r"]) if candidates else None
    # Freeze selection before scoring the later periods; all variants shown for diagnosis only.
    for name in VARIANTS:
        for start,end in ((SPLIT,"2026-07-01"),("2026-07-01",END)):
            print(name,start,end,flush=True)
            results[name][start]=evaluate(minutes,times,events[name],start,end,contract)
    report=dict(decision="NO_LIVE_AUTHORIZATION",selected_on_development=chosen,eligible_development=candidates,
        signal_parity=True,contract=contract,hashes=dict(csv=sha(a.csv),script=sha(__file__),dependencies={n:sha(Path(__file__).with_name(n)) for n in ("m15_strategy_discovery.py","session_strategy_discovery_v3.py","higher_timeframe_discovery_v31.py","exit_laboratory_v32.py","trend_pullback_laboratory_v1.py","trend_pullback_asia_v2.py")}),
        results=results,limitations=["Previously viewed historical periods, not independent holdout; no December data",
        "Fixed 00-06 UTC entry window, first signal per day, structural stop, 2R target, 4h hold and close-confirmed breakeven unchanged",
        "Slope is fast MA change over three completed H1 bars; ADX uses Wilder smoothing and threshold 25; H4 uses SMA20/50",
        "Weekly block bootstrap is approximate, conditional on historical account replay; account balances reset between periods",
        "Later results for nonselected variants descriptive only; no selection on later periods",
        "Historical schedule proxy, minute OHLC, modeled spread/slippage/commission; no margin, swap or actual MT5 reconciliation",
        "No live strategy changes"])
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    (out/"trend-pullback-asia-v3.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print("Selected:",chosen,flush=True)
if __name__=="__main__":main()
