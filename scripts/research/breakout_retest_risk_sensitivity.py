"""Read-only development-only Breakout Retest risk sensitivity.
Requires Python 3.11+. No database or live imports.
"""
import argparse
import hashlib
import json
import math
import statistics
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import m15_strategy_discovery as base
from m15_strategy_discovery import BALANCE, POINT, date, month

CEILINGS=(.01,.015,.02,.025,.03)
EXPECTED="18f562f7b3ba57ff695eee2ca0986c97419fbfb64acbd57a783d8058595c4f5e"

def replay(groups, feats, family, start, end, contract, stress, ceiling, corrected):
    balance=BALANCE; peak=balance; dd=0.; trades=[]; rejected=defaultdict(int); rejected_times=[]
    # Exact same fixed exit geometry for all hypotheses.
    pv,minimum,step,maximum,slip,commission=contract
    position=None
    for i,g in enumerate(groups):
        t=g[0][0]
        if not start<=date(t)<end: continue
        if position is None and i>0 and groups[i-1][0][0]+900==t:
            atr,signals=feats[i-1]
            side=signals.get(family)
            if side:
                # Reject entries lacking a complete eight-bar future horizon only
                # at the predetermined end date, not based on future price/gaps.
                if (t+8*900)>=int(datetime.fromisoformat(end).replace(tzinfo=timezone.utc).timestamp()):
                    rejected["end_boundary"]+=1
                else:
                    bid=g[0][1];spread=g[0][5]*POINT*stress
                    entry=bid+(spread if side==1 else 0)+side*slip*POINT*stress
                    distance=1.5*atr
                    risk_per_lot=(distance/POINT+slip*stress)*pv+commission*stress
                    units=math.floor((balance*.005/risk_per_lot)/step+1e-10)
                    volume=min(units*step,maximum)
                    if volume<minimum:
                        volume=minimum
                    risk=volume*risk_per_lot
                    if balance<=0 or risk>balance*ceiling+1e-8:
                        rejected["minimum_lot_exceeds_risk"]+=1
                        rejected_times.append(t)
                    else:
                        position=dict(side=side,entry=entry,volume=volume,risk=risk,stop=entry-side*distance,
                            target=entry+side*2*distance,opened=t,entry_bid=bid,entry_spread=spread,last=t-60)
        if position is None: continue
        p=position;s=p["side"];exit_price=None
        for tm,o,h,l,c,sp in g:
            ask_offset=sp*POINT*stress if s<0 else 0.
            op,hi,lo,cl=(v+ask_offset for v in (o,h,l,c))
            if tm-p["last"]!=60:
                # Gap exits at first observable quote, including adverse gaps.
                reason="gap";exit_price=op
            elif corrected and tm>=p["opened"]+8*900:
                reason="time";exit_price=op
            elif (lo<=p["stop"] if s>0 else hi>=p["stop"]):
                reason="stop";exit_price=min(op,p["stop"]) if s>0 else max(op,p["stop"])
            elif (hi>=p["target"] if s>0 else lo<=p["target"]):
                reason="target";exit_price=p["target"]
            elif tm>=p["opened"]+8*900:
                reason="time";exit_price=op
            p["last"]=tm
            mark=(exit_price if corrected and exit_price is not None else cl)-s*slip*POINT*stress
            equity=balance+s*(mark-p["entry"])/POINT*pv*p["volume"]-commission*stress*p["volume"]
            peak=max(peak,equity)
            dd=max(dd,(peak-equity)/peak)
            if exit_price is not None:
                fill=exit_price-s*slip*POINT*stress
                pnl=s*(fill-p["entry"])/POINT*pv*p["volume"]-commission*stress*p["volume"]
                balance+=pnl;peak=max(peak,balance);dd=max(dd,(peak-balance)/peak)
                gross=s*(o if reason in ("time","gap") else exit_price-ask_offset)
                # Gross attribution uses bid-equivalent exit, removing modeled entry/exit friction.
                gross_points=(gross-s*p["entry_bid"])/POINT
                net_points=pnl/(pv*p["volume"])
                trades.append(dict(gross_points=gross_points,net_points=net_points,
                    cost_points=gross_points-net_points,planned_risk=p["risk"],opened=p["opened"],closed=tm,pnl=pnl,r=pnl/p["risk"],reason=reason,volume=p["volume"]))
                position=None
                break
        if balance<=0:break
    return trades,dd,dict(rejected),position is not None,rejected_times



def summary(run, baseline_rejected):
    trades,dd,rejected,open_pos,times=run
    result=base.summarize(run[:4],base.START,base.SPLIT)
    # Original summary included the exclusive end month.
    result["monthly"].pop(base.SPLIT[:7],None)
    result["average_monthly"]=result["net_account_units"]/len(result["monthly"])
    added=[t for t in trades if t["opened"] in baseline_rejected]
    result.update(gross_points=sum(t["gross_points"] for t in trades),
        net_points=sum(t["net_points"] for t in trades),
        cost_points=sum(t["cost_points"] for t in trades),
        gross_points_per_trade=statistics.mean(t["gross_points"] for t in trades) if trades else None,
        net_points_per_trade=statistics.mean(t["net_points"] for t in trades) if trades else None,
        previously_risk_rejected=dict(trades=len(added),net=sum(t["pnl"] for t in added),
            mean_r=statistics.mean(t["r"] for t in added) if added else None),
        maximum_planned_risk=max((t["planned_risk"] for t in trades),default=0),
        risk_rejected_signal_times=times,trade_details=trades)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv");p.add_argument("output")
    for arg in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):
        p.add_argument("--"+arg,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True)
    a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or a.maximum_lot<a.minimum_lot or any(abs(v/a.lot_step-round(v/a.lot_step))>1e-8 for v in (a.minimum_lot,a.maximum_lot)):
        raise ValueError("Invalid contract")
    if base.sha(base.__file__)!=EXPECTED:raise ValueError("Frozen detector/replay source mismatch")
    groups=base.load(a.csv)
    # Limit research features and replay to development only.
    groups=[g for g in groups if date(g[0][0])<base.SPLIT]
    feats=base.features(groups)
    legacy={}
    results={}
    for stress in (1.,1.5):
        original=base.replay(groups,feats,"breakout_retest",base.START,base.SPLIT,contract,stress)
        old=replay(groups,feats,"breakout_retest",base.START,base.SPLIT,contract,stress,.01,False)
        if old[1]!=original[1] or old[2]!=original[2] or old[3]!=original[3] or [{k:t[k] for k in ("opened","closed","pnl","r","reason","volume")} for t in old[0]]!=original[0]:
            raise ValueError("Legacy replay parity failed")
        legacy[str(stress)]=summary(old,set(old[4]))
        baseline=None
        for ceiling in CEILINGS:
            print(f"Cost {stress}x / risk ceiling {ceiling*100:g}%",flush=True)
            args=(groups,feats,"breakout_retest",base.START,base.SPLIT,contract,stress,ceiling,True)
            run=replay(*args)
            if run!=replay(*args):raise ValueError("Replay not deterministic")
            if baseline is None:baseline=run
            metrics=summary(run,set(baseline[4]))
            metrics["additional_closed_trades_vs_corrected_baseline"]=len(run[0])-len(baseline[0])
            results.setdefault(f"{ceiling*100:g}%",{})[str(stress)]=metrics
    report=dict(status="EXPLORATORY_ONLY",revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        hashes=dict(csv=base.sha(a.csv),runner=base.sha(__file__),original=base.sha(base.__file__),
        loader=base.sha(Path(__file__).resolve().parents[2]/"backend/django_bridge/ea_bridge/mt5_export.py")),
        contract=contract,window=[base.START,base.SPLIT],target_risk_pct=.5,legacy_baseline=legacy,corrected_risk_sensitivity=results,
        qualifying_ceilings=[k for k,v in results.items() if all(m["screen_pass"] for m in v.values())],
        limitations=["Development only; no candidate promotion or December access",
        "Corrected deadline uses opening quote before intraminute extrema; drawdown no longer uses close after exit",
        "Gross attribution uses bid-equivalent modeled exit, not independent zero-cost replay",
        "Minimum-lot exception allows planned risk above target up to tested ceiling; gaps can exceed ceiling",
        "Ceilings above 2% exceed earlier portfolio limit and are hypothetical only",
        "Prior rejected entries identified by timestamp; trade paths and balances change",
        "M1 OHLC spread proxies; incomplete M15 groups skipped, no swap/margin model; contract units unverified"])
    out=Path(a.output);out.mkdir(parents=True,exist_ok=False)
    stem="breakout-risk-"+datetime.now(timezone.utc).date().isoformat()
    (out/(stem+".json")).write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    lines=["# Breakout Retest risk sensitivity","",f"Revision: {report['revision']}","",f"Hashes: {report['hashes']}","","| Ceiling | Costs | Trades | Net | Monthly | PF | Drawdown % | Rejections |","|---|---|---:|---:|---:|---:|---:|---:|"]
    for k,v in results.items():
        for stress,m in v.items():
            lines.append(f"| {k} | {stress} | {m['trades']} | {m['net_account_units']:.2f} | {m['average_monthly']:.2f} | {m['profit_factor']} | {m['drawdown_close_mark_pct']:.2f} | {m['rejections'].get('minimum_lot_exceeds_risk',0)} |")
    lines+=["","Qualifying ceilings: "+str(report["qualifying_ceilings"]),"","Limitations:"]+["- "+x for x in report["limitations"]]
    (out/(stem+".md")).write_text("\n".join(lines)+"\n")
    print("Qualifying ceilings:",report["qualifying_ceilings"])

if __name__=="__main__":main()
