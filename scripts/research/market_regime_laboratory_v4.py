"""Offline descriptive regime analysis; no filters fitted and no live authorization."""
import argparse
import bisect
import json
import math
import statistics as st
import subprocess
from collections import defaultdict, deque, Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from m15_strategy_discovery import features, replay as legacy, sha, START, SPLIT, END, POINT
from session_strategy_discovery_v3 import load
from exit_laboratory_v32 import entries, replay, geometry, quote, brief, CONFIGS, ts

PERIODS=((START,SPLIT),(SPLIT,"2026-07-01"),("2026-07-01",END))
LONDON=ZoneInfo("Europe/London")
NY=ZoneInfo("America/New_York")

def regimes(groups):
    out={};prev=None;fast=slow=None;tr=deque(maxlen=14)
    atrs=deque(maxlen=96);plus=deque(maxlen=14);minus=deque(maxlen=14);dx=deque(maxlen=14)
    for g in groups:
        t=g[0][0];h=max(m[2] for m in g);l=min(m[3] for m in g);c=g[-1][4]
        if prev is None or t-prev[0]!=900:
            tr.clear();atrs.clear();plus.clear();minus.clear();dx.clear();fast=slow=None;prev=None
        tr.append(max(h-l,abs(h-prev[3]),abs(l-prev[3])) if prev else h-l)
        up=h-prev[1] if prev else 0;dn=prev[2]-l if prev else 0
        plus.append(up if up>max(0,dn) else 0);minus.append(dn if dn>max(0,up) else 0)
        fast=c if fast is None else fast+2/21*(c-fast)
        slow=c if slow is None else slow+2/51*(c-slow)
        atr=st.mean(tr)
        if len(tr)==14:
            d=sum(plus)+sum(minus)
            dx.append(100*abs(sum(plus)-sum(minus))/d if d else 0)
            if atr>0:
                pct=sum(x<=atr for x in atrs)/len(atrs) if len(atrs)>=48 else None
                out[t+900]=dict(adx_sma=st.mean(dx) if len(dx)==14 else None,atr_percentile=pct,ema_separation=abs(fast-slow)/atr)
                atrs.append(atr)
        prev=(t,h,l,c)
    return out

def classify(t,event,reg,row,geom):
    r=reg.get(t,{})
    adx=r.get("adx_sma");pct=r.get("atr_percentile");ema=r.get("ema_separation")
    d=datetime.fromtimestamp(t,timezone.utc);ld=d.astimezone(LONDON);ny=d.astimezone(NY)
    session="overlap" if 8<=ld.hour<17 and 8<=ny.hour<17 else "london" if 8<=ld.hour<17 else "new_york" if 8<=ny.hour<17 else "asia_utc" if d.hour<6 else "other"
    return dict(direction="long" if event[1]==1 else "short",session=session,
        adx="unknown" if adx is None else "low" if adx<20 else "medium" if adx<30 else "high",
        atr_percentile="unknown" if pct is None else "low" if pct<.33 else "medium" if pct<.67 else "high",
        ema_separation="unknown" if ema is None else "low" if ema<.5 else "medium" if ema<1 else "high",
        spread_atr="low" if row[5]*POINT/event[0]<.1 else "high",
        cost_risk="low" if geom[3]<=.15 else "high")

def counterfactual(minutes,times,t,event,contract,stress,end):
    i=bisect.bisect_left(times,t)
    if i==len(times) or times[i]!=t:return None,"missing_entry"
    if t+7200>=ts(end):return None,"boundary"
    row=minutes[i];g=geometry(row,event,contract,stress)
    if g is None:return None,"invalid_geometry"
    entry,dist,per,_=g;s=event[1];pv,minimum,step,maximum,slip,comm=contract
    stop=entry-s*dist;target=entry+s*2*dist;last=t-60;mfe=mae=0.
    for j in range(i,len(minutes)):
        m=minutes[j];tm=m[0]
        if tm>=ts(end):return None,"unclosed"
        op,h,l,c=quote(m,s,stress)
        if tm-last!=60:exit=op;reason="gap"
        elif tm>=t+7200:exit=op;reason="time"
        elif (l<=stop if s>0 else h>=stop):exit=min(op,stop) if s>0 else max(op,stop);reason="stop"
        elif (h>=target if s>0 else l<=target):exit=target;reason="target"
        else:
            # Excursions exclude terminal minute because OHLC ordering is unknown.
            mfe=max(mfe,s*(h-entry)/dist,s*(l-entry)/dist)
            mae=max(mae,-s*(h-entry)/dist,-s*(l-entry)/dist)
            last=tm;continue
        fill=exit-s*slip*POINT*stress
        pnl_per=s*(fill-entry)/POINT*pv-comm*stress
        return dict(t=t,closed=tm,r=pnl_per/per,minimum_risk_units=minimum*per,
            feasible_at_1000=minimum*per<=10,reason=reason,mfe_lower_bound=mfe,mae_lower_bound=mae),None
    return None,"unclosed"

def summary(rows):
    r=[x["r"] for x in rows];loss=-sum(v for v in r if v<0)
    return dict(signals=len(rows),mean_r=st.mean(r) if r else None,
        profit_factor_r=sum(v for v in r if v>0)/loss if loss else None,
        win_rate=sum(v>0 for v in r)/len(r) if r else None,
        median_mfe_lower_bound=st.median(x["mfe_lower_bound"] for x in rows) if rows else None,
        median_mae_lower_bound=st.median(x["mae_lower_bound"] for x in rows) if rows else None,
        exit_reasons=dict(Counter(x["reason"] for x in rows)))

def analyze(minutes,times,events,reg,contract,stress,start,end):
    rows=[];buckets=defaultdict(list);skips=Counter()
    for t,event in sorted(events.items()):
        if not ts(start)<=t<ts(end):continue
        x,err=counterfactual(minutes,times,t,event,contract,stress,end)
        if err:skips[err]+=1;continue
        row=minutes[bisect.bisect_left(times,t)];g=geometry(row,event,contract,stress)
        labels=classify(t,event,reg,row,g)
        rows.append(x)
        for name,value in labels.items():buckets[name+":"+value].append(x)
    return dict(all_fractional_signals=summary(rows),
        feasible_fixed_balance=summary([x for x in rows if x["feasible_at_1000"]]),
        infeasible_fixed_balance=summary([x for x in rows if not x["feasible_at_1000"]]),
        regime_buckets={k:summary(v) for k,v in sorted(buckets.items())},skips=dict(skips))

def reconcile(groups,minutes,times,events,contract,stress):
    a=legacy(groups,features(groups),"breakout_retest",START,SPLIT,contract,stress)
    b=replay(minutes,times,events,START,SPLIT,contract,stress,CONFIGS["baseline"])
    aa={t["opened"]:t for t in a[0]};bb={t["opened"]:t for t in b[0]}
    common=sorted(aa.keys()&bb.keys());only_a=sorted(aa.keys()-bb.keys());only_b=sorted(bb.keys()-aa.keys())
    changed=[dict(opened=t,legacy=aa[t],new=bb[t]) for t in common if abs(aa[t]["pnl"]-bb[t]["pnl"])>1e-8 or aa[t]["closed"]!=bb[t]["closed"] or aa[t]["reason"]!=bb[t]["reason"]]
    return dict(legacy=brief(a),new=brief(b),common_count=len(common),
        legacy_only=only_a,new_only=only_b,changed_common=changed,
        pnl_delta=dict(common=sum(bb[t]["pnl"]-aa[t]["pnl"] for t in common),
            removed=-sum(aa[t]["pnl"] for t in only_a),added=sum(bb[t]["pnl"] for t in only_b)),
        note="Attribution by entry timestamp, not causal isolation: balance and occupied-position effects propagate.")

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("csv");p.add_argument("output")
    for n in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):p.add_argument("--"+n,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True);a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or contract[3]<contract[1] or any(abs(v/contract[2]-round(v/contract[2]))>1e-8 for v in (contract[1],contract[3])):raise ValueError("Invalid contract")
    groups,minutes=load(a.csv);times=[m[0] for m in minutes];ev=entries(groups,minutes);reg=regimes(groups)
    result={}
    for f,e in ev.items():
        result[f]={}
        for start,end in PERIODS:
            print(f,start,end,flush=True)
            result[f][start]={str(s):analyze(minutes,times,e,reg,contract,s,start,end) for s in (1.,1.5)}
            for s in (1.,1.5):
                result[f][start][str(s)]["account_replay"]=brief(replay(minutes,times,e,start,end,contract,s,CONFIGS["baseline"]))
    print("Reconciling legacy and new replays",flush=True)
    rec={str(s):reconcile(groups,minutes,times,ev["breakout_retest"],contract,s) for s in (1.,1.5)}
    report=dict(status="DESCRIPTIVE_ONLY",decision="NO_LIVE_AUTHORIZATION",revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        hashes=dict(csv=sha(a.csv),script=sha(__file__),dependencies={n:sha(Path(__file__).with_name(n)) for n in ("m15_strategy_discovery.py","session_strategy_discovery_v3.py","higher_timeframe_discovery_v31.py","exit_laboratory_v32.py")}),
        contract=contract,periods=PERIODS,results=result,reconciliation=rec,
        limitations=["No fitted filters or inference from subgroup rankings; multiple comparisons and previously viewed periods",
        "ADX is a simple rolling DX average, not Wilder ADX; ATR percentile uses preceding up to 96 contiguous ATR observations",
        "Independent overlapping signal outcomes in fractional diagnostic; not a tradable portfolio or actual dynamic-balance rejection cohort",
        "Fixed balance feasibility uses 1% of 1000 account units; no margin model",
        "MFE/MAE lower bounds exclude exit minute; gap exits use next observable quote",
        "Legacy reconciliation is timestamp attribution, not controlled single-factor causal decomposition",
        "Broker denomination, schedule and costs remain assumptions; no December data, no live changes"])
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    (out/"market-regime-v4.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(report["decision"],flush=True)
if __name__=="__main__":main()
