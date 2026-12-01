"""Asia V6: final exploratory exit screen. Offline only."""
import argparse, bisect, json, math, random, statistics
from collections import defaultdict, Counter
from datetime import datetime, timezone
from pathlib import Path
from m15_strategy_discovery import sha, START, SPLIT, END, BALANCE, POINT, FROZEN_HASH
from session_strategy_discovery_v3 import load
from trend_pullback_asia_v4 import quality_events, flatten, eligible
from trend_pullback_asia_v2 import report_run
from exit_laboratory_v32 import replay, geometry, quote, ts, CONFIGS, excursions

REFERENCES=(("sma_slope","baseline"),("sma_slope","body"),("sma_baseline","chase"))
EXITS={"baseline":(2,4,"be",1),"target15":(1.5,4,"be",1),"target25":(2.5,4,"be",1),"target30":(3,4,"be",1),"be075":(2,4,"be",.75),"be150":(2,4,"be",1.5),"trail15":(2,4,"trail",1),"hold2":(2,2,"be",1),"hold8":(2,8,"be",1)}
PERIODS=((START,SPLIT),(SPLIT,"2026-07-01"),("2026-07-01",END))

def replay_v6(minutes,times,events,start,end,contract,stress,cfg,balance=BALANCE):
    rr,hours,mode,activation=cfg
    filter_cap=None
    pv,minimum,step,maximum,slip,commission=contract
    peak=balance;dd=0.;trades=[];reject=defaultdict(int);p=None
    lo=bisect.bisect_left(times,ts(start));hi=bisect.bisect_left(times,ts(end))
    for i in range(lo,hi):
        row=minutes[i];t=row[0];event=events.get(t)
        if event and p is not None:reject["position_busy"]+=1
        if event and p is None:
            if t+hours*3600>=ts(end):reject["end_boundary"]+=1;continue
            geom=geometry(row,event,contract,stress)
            if geom is None:reject["structural_distance"]+=1;continue
            entry,dist,per,cost=geom
            if filter_cap is not None and cost>filter_cap:reject["cost_filter"]+=1;continue
            lot=min(maximum,max(minimum,math.floor(balance*.005/per/step+1e-10)*step))
            risk=lot*per
            if balance<=0 or risk>balance*.01+1e-8:reject["minimum_lot_exceeds_risk"]+=1;continue
            atr,s,_=event
            p=dict(side=s,entry=entry,dist=dist,atr=atr,stop=entry-s*dist,target=entry+s*rr*dist,
                   opened=t,last=t-60,volume=lot,risk=risk,bid=row[1],best=entry)
        if p is None:continue
        s=p["side"];op,h,l,cl=quote(row,s,stress)
        exit_price=None;reason=None
        if t-p["last"]!=60:exit_price=op;reason="gap"
        elif t>=p["opened"]+hours*3600:exit_price=op;reason="time"
        elif (l<=p["stop"] if s>0 else h>=p["stop"]):
            exit_price=min(op,p["stop"]) if s>0 else max(op,p["stop"]);reason="stop"
        elif (h>=p["target"] if s>0 else l<=p["target"]):exit_price=p["target"];reason="target"
        mark=(cl if exit_price is None else exit_price)-s*slip*POINT*stress
        pnl=s*(mark-p["entry"])/POINT*pv*p["volume"]-commission*stress*p["volume"]
        eq=balance+pnl;peak=max(peak,eq);dd=max(dd,(peak-eq)/peak)
        p["last"]=t
        if exit_price is not None:
            offset=row[5]*POINT*stress if s<0 else 0
            trades.append(dict(opened=p["opened"],closed=t,pnl=pnl,r=pnl/p["risk"],reason=reason,
                volume=p["volume"],gross_points=s*(exit_price-offset-p["bid"])/POINT,
                net_points=pnl/(pv*p["volume"])))
            balance=eq;p=None
        else:
            # Updates are effective NEXT minute only; no same-bar lookahead.
            p["best"]=max(p["best"],cl) if s>0 else min(p["best"],cl)
            if s*(p["best"]-p["entry"])>=activation*p["dist"] and mode!="none":
                be=p["entry"]+s*(slip*POINT*stress+commission*stress/pv*POINT)
                candidate=be if mode=="be" else (max(be,p["best"]-1.5*p["atr"]) if s>0 else min(be,p["best"]+1.5*p["atr"]))
                p["stop"]=max(p["stop"],candidate) if s>0 else min(p["stop"],candidate)
        if balance<=0:break
    return trades,dd,reject,p is not None



def interval(trades):
    blocks=defaultdict(list)
    for t in trades:blocks[t["opened"]//604800].append(t["r"])
    b=[(sum(v),len(v)) for v in blocks.values()]
    if len(b)<2:return None
    rng=random.Random(9203);vals=[]
    for _ in range(40000):
        x=[rng.choice(b) for _ in b];vals.append(sum(v[0] for v in x)/sum(v[1] for v in x))
    vals.sort();a=.05/(len(REFERENCES)*len(EXITS)*len(PERIODS)*2)/2
    return [vals[int(a*len(vals))],vals[min(len(vals)-1,int((1-a)*len(vals)))]]

def evaluate(minutes,times,e,start,end,contract,cfg):
    result={}
    for stress in (1.,1.5):
        run=replay_v6(minutes,times,e,start,end,contract,stress,cfg)
        if cfg==EXITS["baseline"] and run!=replay(minutes,times,e,start,end,contract,stress,CONFIGS["hold4_be"]):
            raise ValueError("Baseline replay parity failed")
        out=report_run(run,e)
        out["weekly_block_adjusted_ci"]=interval(run[0])
        out["net_excluding_top5"]=sum(sorted((t["pnl"] for t in run[0]),reverse=True)[5:])
        out["active_exit_months"]=len(out["monthly_realized_pnl"])
        out["execution_fraction"]=out["trades"]/out["entry_signals"] if out["entry_signals"] else None
        result[str(stress)]=out
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("csv");p.add_argument("output")
    for n in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+n,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True);a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    if sha(a.csv)!=FROZEN_HASH:raise ValueError("Frozen CSV required")
    _,minutes=load(a.csv);times=[m[0] for m in minutes]
    events={};results={};paths={}
    for trend,quality in REFERENCES:
        ref=trend+"__"+quality
        print("Building",ref,flush=True)
        e,d,_=quality_events(minutes,trend,quality);e=flatten(e);events[ref]=e
        if any(not 0<=datetime.fromtimestamp(t,timezone.utc).hour<6 for t in e) or len({t//86400 for t in e})!=len(e):raise ValueError("Session or daily limit violated")
        paths[ref]={start:excursions(minutes,times,e,contract,start,end) for start,end in PERIODS}
        for name,cfg in EXITS.items():
            key=ref+"__"+name
            print("Development",key,flush=True)
            results[key]={"development":evaluate(minutes,times,e,START,SPLIT,contract,cfg)}
    candidates=[k for k,v in results.items() if eligible(v["development"])]
    chosen=max(candidates,key=lambda k:results[k]["development"]["1.5"]["mean_net_r"]) if candidates else None
    for key in results:
        ref,name=key.rsplit("__",1)
        for start,end in PERIODS[1:]:
            print(key,start,flush=True)
            results[key][start]=evaluate(minutes,times,events[ref],start,end,contract,EXITS[name])
    report=dict(decision="NO_LIVE_AUTHORIZATION",selected_on_development=chosen,eligible_development=candidates,baseline_replay_parity=True,contract=contract,configurations=EXITS,references=REFERENCES,results=results,excursions=paths,
        hashes=dict(csv=sha(a.csv),script=sha(__file__),dependencies={n:sha(Path(__file__).with_name(n)) for n in ("m15_strategy_discovery.py","session_strategy_discovery_v3.py","higher_timeframe_discovery_v31.py","exit_laboratory_v32.py","trend_pullback_laboratory_v1.py","trend_pullback_asia_v2.py","trend_pullback_asia_v3.py","trend_pullback_asia_v4.py")}),
        limitations=["Final exploratory screen; all historical periods previously inspected; no independent validation or December data",
        "Market entries, structural initial stop, 0.5% target and 1% planned risk cap unchanged; gap losses may exceed cap",
        "Target and activation multiples refer to initial price stop distance, not net cash R",
        "Trail uses fixed entry ATR and close-confirmed +1R activation; changes effective next minute",
        "Excursions are uncapped hypothetical signal paths ignoring actual exits and sizing, conditional on complete contiguous eight-hour paths at base costs; not realized trade excursions",
        "Period balances reset; weekly block bootstrap approximate and adjusted within V6 only, not across earlier research",
        "Minute OHLC and modeled costs, no broker fill validation, margin or swaps; no live changes"])
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    (out/"trend-pullback-asia-v6.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print("Selected:",chosen,flush=True)
if __name__=="__main__":main()
