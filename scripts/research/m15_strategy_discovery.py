"""Offline M15 hypothesis screening, not live strategy code. Python 3.11+."""
import argparse
import csv
import hashlib
import json
import math
import random
import statistics
import subprocess
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from ea_bridge.mt5_export import server_to_utc, HEADER

FAMILIES = ("trend_pullback", "breakout", "breakout_retest", "range_reversal", "volatility_expansion")
FROZEN_HASH = "c18f599a657d5dcad53bf3a9c8bcfebd09fc3a9a0055d099f33d3d2c30e1fa83"
START = "2024-01-24"
SPLIT = "2026-01-01"
END = "2026-11-21"
BALANCE = 1000.
POINT = .01

def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def load(path):
    if sha(path) != FROZEN_HASH:
        raise ValueError("Only frozen pre-December export is permitted")
    groups = []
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
        if len(current)==15 and current[0][0]%900==0 and current[-1][0]-current[0][0]==840:
            groups.append(current)
    return groups

def features(groups):
    history=deque(maxlen=50)
    tr=deque(maxlen=14)
    out=[]
    fast=slow=None
    for g in groups:
        t,o=g[0][:2]
        h=max(x[2] for x in g)
        l=min(x[3] for x in g)
        c=g[-1][4]
        if history and t-history[-1][0]!=900:
            # Do not bridge gaps for setups or indicators.
            history.clear();tr.clear();fast=slow=None
        prev=history[-1][4] if history else c
        tr.append(max(h-l,abs(h-prev),abs(l-prev)))
        fast=c if fast is None else fast+2/21*(c-fast)
        slow=c if slow is None else slow+2/51*(c-slow)
        signals={}
        atr=statistics.mean(tr)
        if len(history)>=50 and atr>0:
            recent=list(history)[-20:]
            hi=max(b[2] for b in recent);lo=min(b[3] for b in recent)
            prior=list(history)[-21:-1]
            phi=max(b[2] for b in prior);plo=min(b[3] for b in prior)
            last=history[-1]
            if fast>slow and l<=fast and c>fast and c>o: signals["trend_pullback"]=1
            if fast<slow and h>=fast and c<fast and c<o: signals["trend_pullback"]=-1
            if c>hi: signals["breakout"]=1
            if c<lo: signals["breakout"]=-1
            if last[4]>phi and l<=phi and c>phi: signals["breakout_retest"]=1
            if last[4]<plo and h>=plo and c<plo: signals["breakout_retest"]=-1
            if abs(fast-slow)<.3*atr:
                if l<=lo+.25*atr and c>o: signals["range_reversal"]=1
                if h>=hi-.25*atr and c<o: signals["range_reversal"]=-1
            narrow=list(history)[-8:]
            nh=max(b[2] for b in narrow);nl=min(b[3] for b in narrow)
            if nh-nl<=3*atr:
                if c>nh: signals["volatility_expansion"]=1
                if c<nl: signals["volatility_expansion"]=-1
        history.append((t,o,h,l,c))
        out.append((atr,signals))
    return out

def date(t): return datetime.fromtimestamp(t,timezone.utc).date().isoformat()
def month(t): return date(t)[:7]

def replay(groups, feats, family, start, end, contract, stress):
    balance=BALANCE; peak=balance; dd=0.; trades=[]; rejected=defaultdict(int)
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
                    if balance<=0 or risk>balance*.01+1e-8:
                        rejected["minimum_lot_exceeds_risk"]+=1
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
            elif (lo<=p["stop"] if s>0 else hi>=p["stop"]):
                reason="stop";exit_price=min(op,p["stop"]) if s>0 else max(op,p["stop"])
            elif (hi>=p["target"] if s>0 else lo<=p["target"]):
                reason="target";exit_price=p["target"]
            elif tm>=p["opened"]+8*900:
                reason="time";exit_price=op
            p["last"]=tm
            mark=cl-s*slip*POINT*stress
            equity=balance+s*(mark-p["entry"])/POINT*pv*p["volume"]-commission*stress*p["volume"]
            peak=max(peak,equity)
            dd=max(dd,(peak-equity)/peak)
            if exit_price is not None:
                fill=exit_price-s*slip*POINT*stress
                pnl=s*(fill-p["entry"])/POINT*pv*p["volume"]-commission*stress*p["volume"]
                balance+=pnl;peak=max(peak,balance);dd=max(dd,(peak-balance)/peak)
                trades.append(dict(opened=p["opened"],closed=tm,pnl=pnl,r=pnl/p["risk"],reason=reason,volume=p["volume"]))
                position=None
                break
        if balance<=0:break
    return trades,dd,rejected,position is not None

def bootstrap(trades,start,end):
    from datetime import date as D,timedelta
    a=D.fromisoformat(start);b=D.fromisoformat(end)
    days=[(a+timedelta(days=i)).isoformat() for i in range((b-a).days)]
    blocks={d:[0,0.] for d in days}
    for t in trades:
        block=blocks[date(t["opened"])];block[0]+=1;block[1]+=t["r"]
    if not trades:return None
    values=list(blocks.values());rng=random.Random(42);out=[]
    for _ in range(10000):
        sample=rng.choices(values,k=len(values));n=sum(x[0] for x in sample)
        if n:out.append(sum(x[1] for x in sample)/n)
    out.sort()
    return [out[int(.025*(len(out)-1))],out[int(.975*(len(out)-1))]]

def summarize(run,start,end):
    trades,dd,rejected,open_pos=run
    pnl=[t["pnl"] for t in trades];loss=-sum(x for x in pnl if x<0)
    months={}
    y,m=map(int,start[:7].split("-"))
    while f"{y:04d}-{m:02d}"<=end[:7]:
        months[f"{y:04d}-{m:02d}"]=0.;m+=1
        if m==13:y+=1;m=1
    for t in trades:months[month(t["closed"])]+=t["pnl"]
    pf=sum(x for x in pnl if x>0)/loss if loss else None
    ci=bootstrap(trades,start,end)
    net=sum(pnl)
    passed=len(pnl)>=100 and len({month(t["closed"]) for t in trades})>=6 and ci is not None and ci[0]>0 and pf is not None and pf>=1.3 and dd<=.10 and net-sum(sorted([x for x in pnl if x>0],reverse=True)[:5])>0 and not open_pos
    return dict(trades=len(pnl),net_account_units=net,average_monthly=net/len(months),monthly=months,
        profit_factor=pf,drawdown_close_mark_pct=100*dd,net_r_per_trade=statistics.mean(t["r"] for t in trades) if trades else None,
        net_r_ci95=ci,win_rate=sum(x>0 for x in pnl)/len(pnl) if pnl else None,screen_pass=passed,
        rejections=dict(rejected),unclosed_at_end=open_pos,trade_hash=hashlib.sha256(json.dumps(trades,sort_keys=True).encode()).hexdigest())

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv");p.add_argument("output")
    for arg in ("point-value-per-lot","minimum-lot","lot-step","maximum-lot","slippage-points","commission-per-lot"):
        p.add_argument("--"+arg,type=float,required=True)
    p.add_argument("--confirm-account-cents",action="store_true",required=True)
    a=p.parse_args()
    contract=(a.point_value_per_lot,a.minimum_lot,a.lot_step,a.maximum_lot,a.slippage_points,a.commission_per_lot)
    if not all(map(math.isfinite,contract)) or min(contract[:4])<=0 or min(contract[4:])<0 or a.maximum_lot<a.minimum_lot or abs(a.minimum_lot/a.lot_step-round(a.minimum_lot/a.lot_step))>1e-8 or abs(a.maximum_lot/a.lot_step-round(a.maximum_lot/a.lot_step))>1e-8:
        raise ValueError("Invalid contract")
    groups=load(a.csv);feats=features(groups)
    results={}
    for family in FAMILIES:
        print("Development:",family,flush=True)
        results[family]={}
        for stress in (1.,1.5):
            run=replay(groups,feats,family,START,SPLIT,contract,stress)
            repeat=replay(groups,feats,family,START,SPLIT,contract,stress)
            if run!=repeat:raise ValueError("Non-reproducible replay")
            results[family][str(stress)]=summarize(run,START,SPLIT)
    eligible=[f for f in FAMILIES if all(r["screen_pass"] for r in results[f].values())]
    candidate=max(eligible,key=lambda f:results[f]["1.5"]["net_r_per_trade"]) if eligible else None
    evaluation={}
    if candidate:
        for stress in (1.,1.5):
            run=replay(groups,feats,candidate,SPLIT,END,contract,stress)
            if run!=replay(groups,feats,candidate,SPLIT,END,contract,stress):raise ValueError("Non-reproducible replay")
            evaluation[str(stress)]=summarize(run,SPLIT,END)
    report=dict(status="EXPLORATORY_ONLY",revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        hashes=dict(csv=sha(a.csv),script=sha(__file__),loader=sha(Path(__file__).resolve().parents[2]/"backend/django_bridge/ea_bridge/mt5_export.py")),
        contract=contract,development=results,candidate=candidate,historical_evaluation=evaluation,
        decision="NO_CANDIDATE" if not candidate else "EXPLORATORY_PASS" if all(r["screen_pass"] for r in evaluation.values()) else "REJECTED",
        limitations=["Previously viewed historical periods; not independent validation","M1 bid OHLC and exported spread proxies; stop-first","No swap model: overnight and gap risk not fully costed","Drawdown marked at minute close, not tick extrema","Contract values user supplied; no margin model; not live feasibility proof","No December access; no deployment authorization","Simple hypotheses, not current Ramon detectors"])
    output=Path(a.output);output.mkdir(exist_ok=False,parents=True)
    text=json.dumps(report,indent=2,allow_nan=False)
    stem="strategy-discovery-"+datetime.now(timezone.utc).date().isoformat()
    (output/(stem+".json")).write_text(text+"\n")
    (output/(stem+".md")).write_text("# Ramon strategy discovery\n\n"+report["decision"]+"\n\n```json\n"+text+"\n```\n")
    print(report["decision"],flush=True)

if __name__=="__main__":main()
