"""Offline V5 directional and session breakout research, development dates only."""
import calendar
import json
from datetime import date
from types import SimpleNamespace
from django.core.management.base import BaseCommand, CommandError
from django.http import QueryDict
from ea_bridge.replay_backtest import _inputs, run_backtest_data

CANDIDATES = {
    "baseline": ({}, {}),
    "baseline_sell": ({}, {"side":"SELL"}),
    "retest_5_sell": ({"breakout_max_retest_bars":5}, {"side":"SELL"}),
    "retest_8_sell": ({"breakout_max_retest_bars":8}, {"side":"SELL"}),
    "rsi_77_sell": ({"rsi_overbought":77}, {"side":"SELL"}),
    "rsi_77_06_12": ({"rsi_overbought":77}, {"hours":[6,12]}),
    "baseline_06_12": ({}, {"hours":[6,12]}),
}
# Conservative cutoff before the previously used 2025-12-31 split.
DEV_END = date(2025,12,30)

def months(start,end):
    while start<=end:
        last=min(end,date(start.year,start.month,calendar.monthrange(start.year,start.month)[1]))
        yield start,last
        if start.month==12:
            start=date(start.year+1,1,1)
        else:
            start=date(start.year,start.month+1,1)

class Command(BaseCommand):
    help=__doc__
    def add_arguments(self,parser):
        for k in ("source","symbol","start","end"):
            parser.add_argument("--"+k,required=True)
        for k in ("balance","point","tick-size","tick-value","volume-min","volume-step","volume-max","slippage-points","commission-per-lot"):
            parser.add_argument("--"+k,required=True,type=float)
        parser.add_argument("--spread-points",type=float,default=42)
        parser.add_argument("--stress-spread-points",type=float,default=80)
    def handle(self,*args,**opts):
        q=QueryDict(mutable=True)
        for k in ("source","symbol","start","end","balance","point","tick_size","tick_value","volume_min","volume_step","volume_max","slippage_points","commission_per_lot","spread_points"):
            q[k]=str(opts[k])
        q.setlist("setups",["BREAKOUT_RETEST"])
        try:
            data=_inputs(SimpleNamespace(GET=q))
        except (ValueError,KeyError) as exc:
            raise CommandError(str(exc)) from exc
        if data["end"]>DEV_END:
            raise CommandError("Development-only date limit: "+str(DEV_END))
        if not data["spread_points"]<opts["stress_spread_points"]<=100000:
            raise CommandError("Stress spread must exceed baseline")
        reports=[]
        for first,last in months(data["start"],data["end"]):
            fingerprint=None
            for name,(policy,entry_filter) in CANDIDATES.items():
                for cost,spread in (("normal",data["spread_points"]),("stress",opts["stress_spread_points"])):
                    self.stderr.write(f"{first}..{last} {name} {cost}")
                    response=run_backtest_data(dict(data,start=first,end=last,spread_points=spread,
                        opportunity_overrides=policy,breakout_v5_filter=entry_filter),max_candles=10000)
                    result=json.loads(response.content)
                    row=dict(start=str(first),end=str(last),candidate=name,cost=cost,spread_points=spread)
                    if response.status_code!=200:
                        reports.append(dict(row,error=result.get("error"),data_quality=result.get("data_quality")))
                        continue
                    quality=result["data_quality"]
                    if fingerprint is None:
                        fingerprint=quality["history_fingerprint"]
                    elif fingerprint!=quality["history_fingerprint"]:
                        raise CommandError("History changed during matched monthly tests")
                    stats=result["strategies"][0]
                    trades=stats.pop("trades")
                    if entry_filter.get("side") and any(t["side"]!=entry_filter["side"] for t in trades):
                        raise CommandError("Direction filter invariant failed")
                    hours=entry_filter.get("hours")
                    if hours and any(not hours[0] <= (t["opened_at"] % 86400)//3600 < hours[1] for t in trades):
                        raise CommandError("Session filter invariant failed")
                    stats["expectancy"]=sum(t["pnl"] for t in trades)/len(trades) if trades else None
                    stats["gross_wins"]=sum(max(t["pnl"],0) for t in trades)
                    stats["gross_losses"]=-sum(min(t["pnl"],0) for t in trades)
                    stats["minimum_volume_rejections_reported"]=sum(x["count"] for x in stats["rejections"] if x["reason"]=="RISK_BUDGET_BELOW_MINIMUM_VOLUME")
                    reports.append(dict(row,metrics=stats,data_quality=quality,assumptions=result["assumptions"]))
        summaries=[]
        for name in CANDIDATES:
            for cost in ("normal","stress"):
                group=[r for r in reports if r["candidate"]==name and r["cost"]==cost]
                valid=[r["metrics"] for r in group if "metrics" in r]
                n=sum(m["closed_trades"] for m in valid)
                pnl=sum(m["net_gain"] for m in valid)
                losses=sum(m["gross_losses"] for m in valid)
                wins=sum(m["gross_wins"] for m in valid)
                summaries.append(dict(candidate=name,cost=cost,months=len(group),successful_months=len(valid),
                    profitable_months=sum(m["net_gain"]>0 for m in valid),closed_trades=n,
                    summed_independent_month_pnl=pnl if valid else None,
                    average_monthly_account_units=pnl/len(valid) if valid else None,
                    average_monthly_usd_if_cent_account=pnl/len(valid)/100 if valid else None,
                    win_rate_pct=100*sum(m["wins"] for m in valid)/n if n else None,
                    profit_factor=wins/losses if losses else None,expectancy=pnl/n if n else None,
                    worst_month_closed_drawdown_pct=max((m["max_drawdown_pct"] for m in valid),default=None),
                    minimum_volume_rejections_reported=sum(m["minimum_volume_rejections_reported"] for m in valid),
                    minimum_30_closed_trades_met=n>=30))
        self.stdout.write(json.dumps(dict(mode="V5_DEVELOPMENT_REPLAY_ONLY",live_promotion=False,
            source=data["source"],symbol=data["symbol"],development_cutoff=str(DEV_END),
            candidates=CANDIDATES,summaries=summaries,monthly_reports=reports,
            limitations=["Direction/session restrictions applied before simulated fills; exits unrestricted.",
                "V5 hypotheses selected after inspecting V4; not independent validation.",
                "Original discovery rule is different and not implemented in this replay suite.",
                "Monthly balance and position reset; open positions omitted from closed PnL.",
                "Independent monthly estimates, not compounded or continuous equity.",
                "Minimum volume counts come from top-25 reported rejections and may undercount.",
                "Fixed costs, OHLC stop-first, no historical broker fill verification.",
                "Cent conversion conditional on broker denomination; no standard-account projection.",
                "Development sample only, not a fresh out-of-sample validation.",
                "No live orders or settings changed."]),indent=2,default=str))
