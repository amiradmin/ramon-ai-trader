"""Offline diagnostic using November observations only. Run via Django shell.
No writes to the database; no commands sent. Historical ask is approximated.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from statistics import mean, median
import json
import math
from django.conf import settings
from django.db import connection, transaction
from ea_bridge.models import EACommand, EAHeartbeat, LearningTradeOutcome, MarketBar, ScalpObservation
from ea_bridge.account_scope import real_cent_scope

def minute(t):
    return int(t // 60) * 60

def simulate(bars, entry, start, deadline, side, stop, target, point, spread, slip):
    for m in range(minute(start), minute(deadline)+60, 60):
        b = bars.get(m)
        if b is None:
            return dict(status="missing_bar", minute=m)
        offset = spread*point if side < 0 else 0
        op, hi, lo = (b[k]+offset for k in ("open","high","low"))
        if m == minute(deadline):
            reason, price = "EXPERT", op
        elif m < start:
            continue
        elif (lo <= stop if side > 0 else hi >= stop):
            reason, price = "SL", min(op,stop) if side > 0 else max(op,stop)
        elif (hi >= target if side > 0 else lo <= target):
            reason, price = "TP", target
        else:
            continue
        return dict(status="scored", reason=reason, minute=m, exit_price=price-side*slip*point)
    return dict(status="unscored")

def fingerprint(x):
    return sha256(json.dumps(x, sort_keys=True, allow_nan=False).encode()).hexdigest()

def collect():
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("Asia/Tehran")
    begin = datetime(2026,11,1,tzinfo=zone)
    end = datetime(2026,12,1,tzinfo=zone)
    feed = EAHeartbeat.objects.get(instance_id=settings.RAMON_REAL_CENT_INSTANCE)
    if not real_cent_scope(feed)[0]:
        raise ValueError("Invalid account scope")
    scope = dict(instance_id=feed.instance_id,account_login=feed.account_login,symbol=feed.symbol)
    outcomes = list(LearningTradeOutcome.objects.filter(**scope,tags__setup_type="SCALP_M1_PULLBACK",
        closed_at__gte=begin,closed_at__lt=end).order_by("closed_at","trade_id"))
    if len(outcomes)!=17:
        raise ValueError("Expected frozen 17-trade sample; got %s" % len(outcomes))
    cmds = EACommand.objects.filter(**scope,payload__server_name=feed.server_name,
        payload__engine="SCALPER",created_at__lt=end)
    tick = float(feed.payload["symbol_info"]["tick_size"])
    tick_value = float(feed.payload["symbol_info"]["tick_value"])
    rows=[]
    for i,o in enumerate(outcomes,1):
        order=cmds.get(action="OPEN",command_id=o.tags["command_id"])
        close=cmds.filter(action="CLOSE",state="EXECUTED",payload__original_command_id=order.command_id).first()
        p=order.payload
        obs=ScalpObservation.objects.get(pk=p["scalp_observation_id"],source=feed.instance_id,
            account_login=feed.account_login,symbol=feed.symbol,server_name=feed.server_name,
            recorded_at__lt=end)
        s=obs.snapshot
        side=1 if p["side"]=="BUY" else -1
        point=float(p["market_snapshot"]["point"])
        entry=float(o.execution_metrics["entry_price"])
        bid,ask=float(s["bid"]),float(s["ask"])
        quote=ask if side>0 else bid
        start=o.opened_at.timestamp()
        next_start=obs.evaluation_start.timestamp()
        ack=order.completed_at.timestamp()
        deadline=ack+p["max_holding_bars"]*60
        # Compare actual command clock, not a fictional M5 close clock.
        upper=min(end,datetime.fromtimestamp(max(deadline,next_start+p["max_holding_bars"]*60)+120,timezone.utc))
        bars={int(b.timestamp.timestamp()):{k:float(getattr(b,k)) for k in ("open","high","low","close")}
            for b in MarketBar.objects.filter(source=feed.instance_id,symbol=feed.symbol,timeframe="M1",
                timestamp__gte=datetime.fromtimestamp(minute(min(start,next_start,ack)),timezone.utc),
                timestamp__lt=upper)}
        fee=sum(float(o.execution_metrics[k]) for k in ("commission","swap"))
        volume=float(p["volume"])
        factor=volume*tick_value/tick
        if factor<=0 or point<=0 or ask<bid:
            raise ValueError("Invalid quote or contract")
        net=float(o.realized_pnl)
        rows.append(dict(index=i,side=side,entry=entry,signal_bid=bid,signal_ask=ask,
            signal_quote=quote,signal_quote_time=s.get("quote_time"),slippage_points=side*(entry-quote)/point,
            point=point,spread=(ask-bid)/point,start=start,next_start=next_start,ack=ack,
            deadline=deadline,holding=p["max_holding_bars"],command_time=close.created_at.timestamp() if close else None,
            broker_time=o.closed_at.timestamp(),broker_reason=o.tags["exit_reason"],broker_net=net,
            implied_exit=entry+side*(net-fee)/factor,fee=fee,factor=factor,volume=volume,
            stop=float(p["stop_loss"]),target=float(p["take_profit"]),bars=bars))
    return rows

def analyze(rows):
    slips=[r["slippage_points"] for r in rows]
    avg=mean(slips)
    tolerance=median(map(abs,slips))+median(r["spread"] for r in rows)/2
    out=[]
    for r in rows:
        s,p=r["side"],r["point"]
        b=r["bars"].get(minute(r["next_start"]))
        variants={"actual_fill":(r["entry"],r["start"],r["deadline"]),
            "A":(r["signal_quote"]+s*5*p,r["start"],r["deadline"]),
            "C_mean":(r["signal_quote"]+s*avg*p,r["start"],r["deadline"]),
            "C_twice":(r["signal_quote"]+s*2*avg*p,r["start"],r["deadline"]),
            "C_zero":(r["signal_quote"],r["start"],r["deadline"])}
        if b:
            variants["B_proxy"]=(b["open"]+(r["spread"]*p if s>0 else 0)+s*5*p,
                r["next_start"],r["next_start"]+r["holding"]*60)
        result={k:v for k,v in r.items() if k!="bars"}
        result["broker_minute"]=minute(r["broker_time"])
        result["old_rounded_minute"]=math.ceil((r["start"]+r["holding"]*60)/60)*60
        result["models"]={}
        for name,(entry,start,deadline) in variants.items():
            sim=simulate(r["bars"],entry,start,deadline,s,r["stop"],r["target"],p,r["spread"],5)
            if sim["status"]=="scored":
                net=s*(sim["exit_price"]-entry)*r["factor"]+r["fee"]
                sim.update(entry_price=entry,net=net,error=net-r["broker_net"],
                    reason_match=sim["reason"]==r["broker_reason"],
                    candle_match=sim["minute"]==result["broker_minute"],
                    implied_exit_error_points=abs(sim["exit_price"]-r["implied_exit"])/p,
                    within_pnl_tolerance=abs(net-r["broker_net"])<=tolerance*p*r["factor"])
            result["models"][name]=sim
        out.append(result)
    summary={}
    for name in sorted({k for r in out for k in r["models"]}):
        scored=[(r,r["models"][name]) for r in out if r["models"].get(name,{}).get("status")=="scored"]
        summary[name]=dict(scored=len(scored),broker_net=sum(r["broker_net"] for r,m in scored),
            replay_net=sum(m["net"] for r,m in scored),reason_matches=sum(m["reason_match"] for r,m in scored),
            timer_candle_matches=sum(m["candle_match"] for r,m in scored if r["broker_reason"]=="EXPERT"),
            pnl_tolerance_matches=sum(m["within_pnl_tolerance"] for r,m in scored),
            within_spread=sum(m["implied_exit_error_points"]<=r["spread"] for r,m in scored))
    return dict(status="APPROXIMATE_DIAGNOSTIC_NOT_VALIDATION",date=datetime.now(timezone.utc).date().isoformat(),
        input_sha256=fingerprint(rows),slippage=dict(values=slips,mean=avg,median=median(slips),range=[min(slips),max(slips)]),
        tolerance_points=tolerance,summary=summary,trades=out,
        limitations=["Signal quote from observation; actual signal timestamp used only as a quote proxy",
            "Historical spread unavailable in MarketBar; frozen observation spread used for all prices",
            "No ticks; minute opening proxy at acknowledgement deadline",
            "A/C use actual entry timestamp for timing isolation; B uses next minute",
            "Current contract tick value assumed valid for historical trades",
            "Stop-first OHLC ordering; partial entry and deadline candles omit extrema",
            "Not a final Step 2 pass; no December data or live writes"])

def main():
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows=collect()
    print(json.dumps(analyze(rows),indent=2,allow_nan=False))

if __name__=="__main__":
    main()
