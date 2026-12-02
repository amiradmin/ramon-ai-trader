"""Read-only historical diagnostics for the independent breakout worker."""
from collections import Counter
from datetime import timedelta
import json

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ea_bridge.models import DecisionEvaluation, EACommand, MarketBar, StrategyWorkerControl


SETUP = "BREAKOUT_RETEST"


def build_report(control, start, end):
    scope = dict(instance_id=control.source, account_login=control.account_login,
                 server_name=control.server_name, symbol=control.symbol)
    rows = DecisionEvaluation.objects.filter(
        **scope, features__strategy_setup=SETUP,
        created_at__gte=start, created_at__lte=end
    ).select_related("verdict").order_by("created_at", "pk")
    reasons, actions, verdicts, stages, checks = (Counter() for _ in range(5))
    latest_by_bar = {}
    missing_bar = 0
    approved = 0
    first = last = None
    for row in rows.iterator(chunk_size=100):
        first = first or row.created_at
        last = row.created_at
        reasons[row.rationale_code] += 1
        actions[row.action] += 1
        verdicts[row.verdict.reason_code] += 1
        approved += int(row.verdict.approved)
        features = row.features
        bar = (features.get("market_snapshot") or {}).get("bar_time")
        if bar is None:
            missing_bar += 1
        else:
            latest_by_bar[str(bar)] = row.rationale_code
        for name, stage in (features.get("stages") or {}).items():
            if not isinstance(stage, dict):
                continue
            stages[f"{name}: {stage.get('reason') or 'NO_REASON'}"] += 1
            if name == "opportunities":
                for check in stage.get("checks") or []:
                    if isinstance(check, dict):
                        checks[f"{check.get('name', 'UNKNOWN')}: {check.get('status') or 'UNKNOWN'}"] += 1
    commands = EACommand.objects.filter(
        instance_id=control.source, account_login=control.account_login,
        symbol=control.symbol, payload__server_name=control.server_name,
        payload__strategy_setup=SETUP, action="OPEN",
        created_at__gte=start, created_at__lte=end)
    states = Counter(commands.values_list("state", flat=True))
    bars = MarketBar.objects.filter(source=control.source, symbol=control.symbol,
        timeframe="M15", timestamp__gte=start, timestamp__lte=end-timedelta(minutes=15))
    return {
        "strategy": SETUP, "start_utc": start, "end_utc": end,
        "source": control.source, "symbol": control.symbol,
        "worker": {"state": control.state, "automatic": control.automatic,
                   "last_seen": control.last_seen,
                   "latest_reason": control.latest.get("reason"),
                   "latest_command_reason": control.latest.get("command_reason")},
        "evaluation_count": sum(reasons.values()),
        "first_evaluation": first, "last_evaluation": last,
        "distinct_evaluated_bars": len(latest_by_bar),
        "evaluations_without_bar_time": missing_bar,
        "stored_closed_m15_bars_in_window": bars.count(),
        "evaluation_reasons": dict(reasons.most_common()),
        "latest_reason_per_distinct_bar": dict(Counter(latest_by_bar.values()).most_common()),
        "actions": dict(actions), "risk_approved_evaluations": approved,
        "risk_verdict_reasons": dict(verdicts.most_common()),
        "stage_reasons": dict(stages.most_common()),
        "opportunity_check_statuses": dict(checks.most_common()),
        "open_command_states": dict(states),
        "executed_open_commands": states.get("EXECUTED", 0),
        "limitations": [
            "Repeated evaluations may refer to the same candle.",
            "Stored candles are not an exchange-session-adjusted expected count.",
            "Worker readiness failures before evaluation may not be persisted.",
            "Executed commands are not independently reconciled against broker fills.",
            "This is a historical audit, not a counterfactual backtest or replay."
        ],
    }


class Command(BaseCommand):
    help = "Read-only BREAKOUT_RETEST evaluation and order-command audit."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=48)

    def handle(self, *args, **options):
        hours = options["hours"]
        if not 1 <= hours <= 168:
            raise CommandError("--hours must be between 1 and 168")
        control = StrategyWorkerControl.objects.filter(setup=SETUP).first()
        if control is None:
            raise CommandError("BREAKOUT_RETEST worker control not found")
        end = timezone.now()
        report = build_report(control, end-timedelta(hours=hours), end)
        self.stdout.write(json.dumps(report, indent=2, default=str))
