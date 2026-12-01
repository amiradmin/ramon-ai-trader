"""Read-only Asia paper cohort reporting; no order controls."""
import json
import math
from pathlib import Path
from datetime import datetime, timezone as utc
from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.views.decorators.cache import never_cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

STATE=Path("/shadow-data/asia-v7.1.json")

@staff_member_required
@require_GET
@never_cache
def report(request):
    try:
        data=json.loads(STATE.read_text(),parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
        if data.get("version")!="asia-v7.1" or data.get("mode")!="PAPER_ONLY" or data["config"]["symbol"]!="XAUUSD_l":
            raise ValueError("Unexpected cohort")
        trades=data["trades"]
        if not isinstance(trades,list) or not isinstance(data["signals"],list):raise ValueError("Invalid history")
        stamp=parse_datetime(data["updated_at"])
        now=timezone.now()
        age=(now-stamp).total_seconds()
        pnl=[float(t["pnl"]) for t in trades]
        if not all(math.isfinite(x) for x in pnl):raise ValueError("Invalid PnL")
        month=now.astimezone(utc.utc).strftime("%Y-%m")
        monthly=[float(t["pnl"]) for t in trades if datetime.fromtimestamp(t["closed"],utc.utc).strftime("%Y-%m")==month]
        losses=-sum(x for x in pnl if x<0)
        data["summary"]=dict(net_profit=sum(pnl),monthly_profit=sum(monthly),month_utc=month,monthly_target=50,
            closed_trades=len(pnl),win_rate_pct=100*sum(x>1e-8 for x in pnl)/len(pnl) if pnl else None,
            profit_factor=sum(x for x in pnl if x>0)/losses if losses>1e-8 else None,
            report_age_seconds=round(age,1),report_fresh=0<=age<=60,
            signal_evaluation_verified=bool(data["last_checked"]),
            execution_parity="UNVERIFIED_QUOTE_SAMPLED",
            live_authorization=False)
        response=JsonResponse(data,json_dumps_params={"allow_nan":False})
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
        return JsonResponse({"error":"Asia paper cohort unavailable or invalid"},status=503)
    if request.GET.get("download")=="1":
        response["Content-Disposition"]='attachment; filename="asia-forward-v7.1.json"'
    return response
