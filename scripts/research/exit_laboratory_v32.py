"""Offline exit experiments; never creates orders or reads live account state."""
import argparse
import bisect
import json
import math
import statistics
import subprocess
from collections import defaultdict, Counter
from datetime import datetime, timezone
from pathlib import Path
from m15_strategy_discovery import features, sha, START, END, BALANCE, POINT
from session_strategy_discovery_v3 import load, metrics
from higher_timeframe_discovery_v31 import build_events

# One-factor changes plus two predeclared combinations, not a Cartesian search.
CONFIGS={
 "baseline":(2,2,"none",None),
 "target_1_5":(1.5,2,"none",None),
 "target_3":(3,2,"none",None),
 "hold_4":(2,4,"none",None),
 "hold_8":(2,8,"none",None),
 "breakeven":(2,2,"be",None),
 "atr_trail":(2,2,"trail",None),
 "cost_filter":(2,2,"none",.15),
 "hold4_be":(2,4,"be",None),
 "hold4_trail":(2,4,"trail",None),
}
FAMILIES=("breakout_retest","m15_h1_pullback")
FOLDS=(("2025-01-01","2025-07-01"),("2025-07-01","2026-01-01"),
       ("2026-01-01","2026-07-01"),("2026-07-01",END))

def ts(d):return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp())

def entries(groups,minutes):
    out={f:{} for f in FAMILIES}
    for g,(atr,sig) in zip(groups,features(groups)):
        if "breakout_retest" in sig:
            out["breakout_retest"][g[0][0]+900]=(atr,sig["breakout_retest"],None)
    h,_=build_events(minutes)
    for t,(atr,sig) in h.get("m15_h1_pullback",{}).items():
        side,level=sig["m15_h1_pullback"]
        out["m15_h1_pullback"][t]=(atr,side,level)
    return out

def geometry(row,event,contract,stress):
    t,o,h,l,c,sp=row;atr,s,level=event
    pv,minimum,step,maximum,slip,commission=contract
    entry=o+(sp*POINT*stress if s==1 else 0)+s*slip*POINT*stress
    dist=1.5*atr if level is None else s*(entry-level)+.25*atr
    if dist<=0 or (level is not None and not .5*atr<=dist<=3.5*atr):return None
    per=(dist/POINT+slip*stress)*pv+commission*stress
    cost=(sp+2*slip)*stress*pv+commission*stress
    return entry,dist,per,cost/per

def quote(row,s,stress):
    offset=row[5]*POINT*stress if s<0 else 0
    return tuple(x+offset for x in row[1:5])

def excursions(minutes,times,events,contract,start,end):
    # Fixed eight-hour signal paths, ignoring stops/targets and sizing.
    # Only complete contiguous paths; explicitly count censored signals.
    vals=[];counts=Counter()
    for t,event in events.items():
        if not ts(start)<=t<ts(end):continue
        if t+28800>=ts(end):counts["boundary"]+=1;continue
        i=bisect.bisect_left(times,t)
        if i>=len(times) or times[i]!=t:counts["missing_entry"]+=1;continue
        geom=geometry(minutes[i],event,contract,1.)
        if geom is None:counts["invalid_geometry"]+=1;continue
        path=minutes[i:i+480]
        if len(path)!=480 or path[-1][0]!=t+479*60:counts["gap_censored"]+=1;continue
        entry,dist,_,_=geom;s=event[1]
        row={}
        for hours in (2,4,8):
            extremes=[s*(v-entry)/dist for m in path[:hours*60] for v in quote(m,s,1.)[1:3]]
            row[str(hours)]=(max(0,max(extremes)),max(0,-min(extremes)))
        vals.append(row)
    return {"complete_paths":len(vals),"censored":dict(counts),"horizons":{str(h):{
        "median_mfe_R":statistics.median(v[str(h)][0] for v in vals) if vals else None,
        "median_mae_R":statistics.median(v[str(h)][1] for v in vals) if vals else None,
        "fraction_reaches_2R":sum(v[str(h)][0]>=2 for v in vals)/len(vals) if vals else None
        } for h in (2,4,8)}}

def replay(minutes,times,events,start,end,contract,stress,cfg,balance=BALANCE):
    rr,hours,mode,filter_cap=cfg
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
            if s*(p["best"]-p["entry"])>=p["dist"] and mode!="none":
                be=p["entry"]+s*(slip*POINT*stress+commission*stress/pv*POINT)
                candidate=be if mode=="be" else (max(be,p["best"]-1.5*p["atr"]) if s>0 else min(be,p["best"]+1.5*p["atr"]))
                p["stop"]=max(p["stop"],candidate) if s>0 else min(p["stop"],candidate)
        if balance<=0:break
    return trades,dd,reject,p is not None

def brief(run):
    trades,dd,reject,opened=run
    pnl=[t["pnl"] for t in trades];loss=-sum(x for x in pnl if x<0)
    return dict(trades=len(trades),net_account_units=sum(pnl),profit_factor=sum(x for x in pnl if x>0)/loss if loss else None,
        drawdown_pct=100*dd,mean_net_r=statistics.mean(t["r"] for t in trades) if trades else None,
        unclosed=opened,rejections=dict(reject),exit_reasons=dict(Counter(t["reason"] for t in trades)))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv");p.add_argument("output")
    for arg in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+arg,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True)
    a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    groups,minutes=load(a.csv);times=[m[0] for m in minutes];ev=entries(groups,minutes)
    result={}
    for f in FAMILIES:
        e=ev[f];print("Excursions:",f,flush=True)
        item={"excursions_development":excursions(minutes,times,e,contract,START,"2025-01-01"),"folds":[]}
        for start,end in FOLDS:
            print(f,start,end,flush=True)
            train={}
            for name,cfg in CONFIGS.items():
                train[name]={str(st):brief(replay(minutes,times,e,START,start,contract,st,cfg)) for st in (1.,1.5)}
            eligible=[n for n,v in train.items() if all(x["trades"]>=100 and x["profit_factor"] is not None and x["profit_factor"]>=1.3 and x["drawdown_pct"]<=10 and x["net_account_units"]>0 and not x["unclosed"] for x in v.values())]
            chosen=max(eligible,key=lambda n:train[n]["1.5"]["mean_net_r"]) if eligible else None
            fold=dict(start=start,end=end,training=train,selected=chosen,test={},baseline={})
            for st in (1.,1.5):
                base=replay(minutes,times,e,start,end,contract,st,CONFIGS["baseline"])
                fold["baseline"][str(st)]=brief(base)
                if chosen:
                    run=replay(minutes,times,e,start,end,contract,st,CONFIGS[chosen])
                    if run!=replay(minutes,times,e,start,end,contract,st,CONFIGS[chosen]):raise ValueError("Nondeterministic")
                    fold["test"][str(st)]=metrics(run,start,end)
            item["folds"].append(fold)
        # Independent fold account resets: do not claim continuous portfolio returns.
        item["selected_folds"]=sum(x["selected"] is not None for x in item["folds"])
        item["fold_net_sum"]={str(st):sum(x["test"].get(str(st),{}).get("net_account_units",0) for x in item["folds"]) for st in (1.,1.5)}
        result[f]=item
    report=dict(status="EXPLORATORY_ONLY",decision="REVIEW_REQUIRED_NO_LIVE_AUTHORIZATION",revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),hashes=dict(csv=sha(a.csv),script=sha(__file__),dependencies={n:sha(Path(__file__).with_name(n)) for n in ("m15_strategy_discovery.py","session_strategy_discovery_v3.py","higher_timeframe_discovery_v31.py")}),contract=contract,configurations=CONFIGS,results=result,
      limitations=["Frozen signal rules, all observable M1 entry minutes including incomplete M15 groups: breakout baseline not exact legacy replay parity","Previously viewed historical data; expanding training and nonoverlapping tests, independent balance resets each fold","Training selection uses descriptive PF/risk gates, not confidence bounds; held-out per-fold metrics retain original strict screen, no aggregate acceptance claim","Eight-hour excursions condition on complete paths and ignore exits, no intraminute ordering","Close-confirmed +1R management, fixed entry ATR trail, costs modeled; breakeven not guaranteed","No margin, swap or tick model, broker schedule and denomination unverified; no December or live changes"])
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    (out/"exit-laboratory-v32.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(report["decision"],flush=True)

if __name__=="__main__":main()
