"""Read-only one-factor signal sensitivity on recent recorded live evidence."""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone as utc
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
import json

from ea_bridge.models import DecisionEvaluation, StrategyWorkerControl
from ea_bridge.strategy_evidence import quality_issues, code_checksums
from ramon_pipeline.signalflow.opportunities import OpportunityConfig, OpportunityDetector
from .preview_breakout_retest_research import signal

# Fixed post-discovery window, not the sealed historical research sample.
START = datetime(2026, 11, 30, 6, 56, tzinfo=utc.utc)
END = datetime(2026, 12, 2, 6, 56, tzinfo=utc.utc)
VARIANTS = [
    ("baseline", None, None),
    *[(f"rsi_{v}", "rsi_overbought", v) for v in (77,80,85)],
    *[(f"buffer_{v}", "breakout_buffer_atr", v) for v in (.05,.075)],
    *[(f"tolerance_{v}", "breakout_retest_tolerance_atr", v) for v in (.30,.35,.50)],
    *[(f"retest_bars_{v}", "breakout_max_retest_bars", v) for v in (4,5,6,8)],
    *[(f"lookback_{v}", "breakout_lookback", v) for v in (10,15,30)],
]


def evaluate(cfg, policy, raw, symbol):
    detector = OpportunityDetector(config=cfg, minimum_score=policy["minimum_score"])
    detector.minimum_score = policy["minimum_score"]
    detector.trading_settings = policy["trading_settings"]
    result = detector.evaluate_candidates(dict(bars=raw, symbol=symbol,
        timeframe="M15", last_bar_closed=True))
    candidate = next((x for x in result if x.get("setup_name") == "breakout_retest"), None)
    if candidate is None or candidate.get("reason") == "OPPORTUNITY_EVALUATION_ERROR":
        raise ValueError("Missing or failed breakout candidate")
    return candidate


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        control = StrategyWorkerControl.objects.filter(setup="BREAKOUT_RETEST").first()
        if not control:
            raise CommandError("Missing BREAKOUT_RETEST worker")
        qs = DecisionEvaluation.objects.filter(instance_id=control.source,
            account_login=control.account_login, server_name=control.server_name,
            symbol=control.symbol, features__strategy_setup="BREAKOUT_RETEST",
            created_at__gte=START, created_at__lt=END).order_by("-created_at", "-pk")
        seen, rows, excluded = set(), [], Counter()
        variants = {name: {"reason_counts": Counter(), "approved_bars": 0,
            "unique_signal_keys": set(), "new_vs_baseline": 0}
            for name, _, _ in VARIANTS}
        discovery = Counter()
        hashes = {k:v for k,v in code_checksums().items()
                  if k.startswith("ramon_pipeline/signalflow/")}
        for row in qs.iterator(chunk_size=50):
            f = row.features
            bar = (f.get("market_snapshot") or {}).get("bar_time")
            if bar is None:
                excluded["MISSING_BAR_TIME"] += 1
                continue
            if bar in seen:
                continue
            seen.add(bar)
            e = f.get("input_evidence") or {}
            p = f.get("effective_policy") or {}
            if quality_issues(e, row.created_at) or not p:
                excluded["INVALID_OR_MISSING_EVIDENCE"] += 1
                continue
            old = {k:v for k,v in (e.get("source_sha256") or {}).items()
                   if k.startswith("ramon_pipeline/signalflow/")}
            if not hashes or old != hashes:
                excluded["SIGNALFLOW_HASH_MISMATCH"] += 1
                continue
            try:
                raw = e["inputs"]["bars"]
                cfg = OpportunityConfig(**p["opportunities"])
                stage = (f.get("stages") or {}).get("opportunities") or {}
                baseline = evaluate(cfg,p,raw,control.symbol)
                if (baseline.get("reason"), baseline.get("approved")) != (stage.get("reason"),stage.get("approved")):
                    excluded["BASELINE_MISMATCH"] += 1
                    continue
                results = {"baseline":baseline}
                for name, key, value in VARIANTS[1:]:
                    results[name] = evaluate(replace(cfg, **{key:value}),p,raw,control.symbol)
                side, atr, reason = signal([
                    (datetime.fromtimestamp(b["time"],utc.utc),float(b["open"]),
                     float(b["high"]),float(b["low"]),float(b["close"])) for b in raw])
            except Exception as exc:
                excluded[f"ERROR:{type(exc).__name__}"] += 1
                continue
            discovery[reason] += 1
            if side:
                discovery[f"SIGNAL_{side}"] += 1
            detail = {"bar_time":bar,"evaluation_id":row.pk,"original_discovery_side":side,
                      "original_discovery_reason":reason,"variants":{}}
            for name, result in results.items():
                stat=variants[name]
                stat["reason_counts"][result["reason"]] += 1
                if result.get("approved"):
                    stat["approved_bars"] += 1
                    if result.get("dedupe_key"):
                        stat["unique_signal_keys"].add(result["dedupe_key"])
                    stat["new_vs_baseline"] += int(not baseline.get("approved"))
                detail["variants"][name] = {k:result.get(k) for k in ("reason","approved","side","score","dedupe_key")}
            rows.append(detail)
        for stat in variants.values():
            stat["unique_signal_keys"] = len(stat["unique_signal_keys"])
        report=dict(mode="OFFLINE_SIGNAL_SENSITIVITY_ONLY",start=START,end=END,
                    distinct_bars=len(seen),eligible_bars=len(rows),excluded=dict(excluded),
                    variants=variants,original_discovery=dict(discovery),candles=list(reversed(rows)),
                    limitations=["Only recorded post-discovery inputs; no sealed holdout read.",
                        "One factor changed at a time; original discovery evaluated independently.",
                        "No full timing, sizing, deduplication state, fills, exit simulation or PnL.",
                        "Approval counts are not trades or evidence of profitability.",
                        "No live settings or orders are changed."])
        self.stdout.write(json.dumps(report,indent=2,default=str))
