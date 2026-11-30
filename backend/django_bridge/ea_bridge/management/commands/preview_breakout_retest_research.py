"""Read-only live-quote preview of the frozen M15 discovery hypothesis.

Not an order engine. Does not change strategy controls or create commands.
"""
import json
import math
from datetime import timedelta
from statistics import mean

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone
from ea_bridge.models import MarketBar
from ea_bridge.strategy_worker import configured_feed, strategy_readiness
from ea_bridge.live_strategy_settings import broker_symbol_spec, _effective_base, live_risk_ceiling

VERSION = "breakout-retest-discovery-v1"
TARGET_RISK = .005
RESEARCH_CEILING = .01
SLIPPAGE_POINTS = 5.
COMMISSION_PER_LOT = 5.
HOLD_SECONDS = 7200

def signal(bars):
    """51 consecutive closed M15 bars, matching discovery warm-up and rule."""
    if len(bars) < 51:
        return None, None, "WARMUP"
    b = bars[-51:]
    if any((y[0]-x[0]).total_seconds()!=900 for x,y in zip(b,b[1:])):
        return None, None, "DATA_GAP"
    atr=mean(max(y[2]-y[3],abs(y[2]-x[4]),abs(y[3]-x[4])) for x,y in zip(b[-15:-1],b[-14:]))
    if not math.isfinite(atr) or atr<=0:
        return None,None,"INVALID_ATR"
    prior=b[-22:-2]
    hi=max(x[2] for x in prior);lo=min(x[3] for x in prior)
    last,cur=b[-2:]
    if last[4]>hi and cur[3]<=hi and cur[4]>hi:
        return "BUY",atr,"RETEST_CONFIRMED"
    if last[4]<lo and cur[2]>=lo and cur[4]<lo:
        return "SELL",atr,"RETEST_CONFIRMED"
    return None,atr,"NO_RETEST"

def plan(side,atr,bid,ask,point,tick_size,tick_value,minimum,step,maximum,balance,ceiling):
    values=(atr,bid,ask,point,tick_size,tick_value,minimum,step,maximum,balance,ceiling)
    if not all(math.isfinite(x) and x>0 for x in values) or ask<bid or maximum<minimum:
        raise ValueError("Invalid broker inputs")
    if any(abs(x/step-round(x/step))>1e-8 for x in (minimum,maximum)):
        raise ValueError("Invalid volume grid")
    direction=1 if side=="BUY" else -1
    entry=(ask if direction==1 else bid)+direction*SLIPPAGE_POINTS*point
    distance=1.5*atr
    per_lot=(distance+SLIPPAGE_POINTS*point)/tick_size*tick_value+COMMISSION_PER_LOT
    lot=min(maximum,max(minimum,math.floor(balance*TARGET_RISK/per_lot/step+1e-10)*step))
    risk=lot*per_lot
    return dict(entry_proxy=entry,stop_proxy=entry-direction*distance,
        target_proxy=entry+direction*2*distance,volume=lot,planned_risk=risk,
        planned_risk_pct=100*risk/balance,eligible_under_ceiling=risk<=balance*ceiling+1e-8,
        ceiling_pct=100*ceiling,holding_seconds=HOLD_SECONDS,
        note="Unrounded research prices, no execution or margin authorization")

class Command(BaseCommand):
    help=__doc__

    def handle(self,*args,**options):
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            now=timezone.now()
            f=configured_feed()
            ready=strategy_readiness(f,now=now)
            report=dict(mode="SHADOW_ONLY_NO_ORDER",version=VERSION,readiness=ready,
                evaluated_at=now.isoformat(),live_strategy_unchanged=True,
                reference=dict(monthly_account_units=2.2340625,total_account_units=53.6175,
                    drawdown_pct=14.026905,stress_net=-44.6535714,validated=False))
            if ready=="READY":
                p=f.payload
                bars=list(MarketBar.objects.filter(source=f.instance_id,symbol=f.symbol,timeframe="M15",
                    timestamp__lte=now-timedelta(minutes=15),received_at__lte=now
                    ).order_by("-timestamp")[:51])[::-1]
                side,atr,reason=signal([(b.timestamp,float(b.open),float(b.high),float(b.low),float(b.close)) for b in bars])
                report.update(symbol=f.symbol,signal=side,atr=atr,reason=reason)
                if bars:
                    age=(now-bars[-1].timestamp-timedelta(minutes=15)).total_seconds()
                    report["seconds_since_signal_close"]=age
                    if not 0<=age<900:
                        report.update(signal=None,reason="STALE_BAR")
                        side=None
                if side:
                    try:
                        q=p["quote"];spec=broker_symbol_spec(p);account=p["account"]
                        inputs=(side,atr,float(q["bid"]),float(q["ask"]),float(spec["point"]),
                            float(spec["tick_size"]),float(spec["tick_value"]),float(spec["volume_min"]),
                            float(spec["volume_step"]),float(spec["volume_max"]),float(account["balance"]))
                        cap=live_risk_ceiling("BREAKOUT_RETEST",_effective_base())/100
                        report["research_plan"]=plan(*inputs,RESEARCH_CEILING)
                        report["current_live_ceiling_plan"]=plan(*inputs,cap)
                        report["next_open_proxy_only"]=True
                    except (KeyError,TypeError,ValueError,OverflowError) as e:
                        report.update(reason="BROKER_SPEC_UNAVAILABLE",detail=str(e))
            report["limitations"]=["Live quote may differ from historical next-minute open",
                "Commission and slippage assumptions, account denomination unverified",
                "No margin, tick-level fill, stop rounding, timed-close or execution integration",
                "Research failed drawdown and cost stress gates; no live deployment authorized"]
        self.stdout.write(json.dumps(report,indent=2,allow_nan=False))
