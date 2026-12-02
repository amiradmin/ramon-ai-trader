"""Offline structural diagnostics using captured live inputs; never submits orders."""
from collections import Counter
from datetime import timedelta
import json
import math

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from ea_bridge.models import DecisionEvaluation, StrategyWorkerControl
from ea_bridge.strategy_evidence import quality_issues, code_checksums
from ramon_pipeline.signalflow.opportunities import (
    OpportunityConfig, OpportunityDetector, _parse_bars, _compute_indicators,
    _classify_regime,
)


def trace_geometry(bars, ind, config, sign):
    t = len(bars.close) - 1
    atr = ind.atr[t]
    if not math.isfinite(atr) or atr <= 0:
        return []
    high = bars.high if sign == 1 else [-x for x in bars.low]
    low = bars.low if sign == 1 else [-x for x in bars.high]
    close = bars.close if sign == 1 else [-x for x in bars.close]
    attempts = []
    first = max(config.breakout_lookback, t-config.breakout_max_retest_bars-1)
    for b in range(t-2, first-1, -1):
        level = max(high[b-config.breakout_lookback:b])
        ba = ind.atr[b]
        if not math.isfinite(ba) or ba <= 0:
            attempts.append({"breakout_time": bars.times[b], "failure": "INVALID_BREAKOUT_ATR"})
            continue
        strength = (close[b]-level)/ba
        item = {"breakout_time": bars.times[b], "level": sign*level,
                "breakout_atr": ba, "strength_atr": strength,
                "required_buffer_atr": config.breakout_buffer_atr,
                "bars_since_breakout": t-b, "retests": []}
        attempts.append(item)
        if close[b] <= level + config.breakout_buffer_atr*ba:
            item["failure"] = "BREAKOUT_BUFFER_NOT_EXCEEDED"
            continue
        item["failure"] = "NO_CONFIRMED_RETEST"
        for r in range(b+1, min(t, b+config.breakout_max_retest_bars+1)):
            gap = low[r]-level
            if abs(gap) > config.breakout_retest_tolerance_atr*atr:
                failure = "RETEST_OUTSIDE_TOLERANCE"
            elif close[r] < level:
                failure = "RETEST_CLOSE_WRONG_SIDE"
            elif any(x < level for x in close[r:t+1]):
                failure = "LEVEL_LOST_AFTER_RETEST"
            elif close[t] <= high[r]:
                failure = "CONTINUATION_NOT_CONFIRMED"
            else:
                failure = "GEOMETRY_CONFIRMED"
            item["retests"].append({"time": bars.times[r], "age": r-b,
                "gap_atr": gap/atr, "tolerance_atr": config.breakout_retest_tolerance_atr,
                "retest_close": sign*close[r], "confirmation_close": sign*close[t],
                "required_confirmation_level": sign*high[r], "failure": failure})
            if failure == "GEOMETRY_CONFIRMED":
                item["failure"] = failure
                return attempts
    return attempts


class Command(BaseCommand):
    help = "Offline BREAKOUT_RETEST geometry and opportunity-stage replay from recorded evidence."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=48)

    def handle(self, *args, **options):
        hours = options["hours"]
        if not 1 <= hours <= 168:
            raise CommandError("--hours must be between 1 and 168")
        control = StrategyWorkerControl.objects.filter(setup="BREAKOUT_RETEST").first()
        if control is None:
            raise CommandError("BREAKOUT_RETEST worker control not found")
        end = timezone.now()
        start = end-timedelta(hours=hours)
        qs = DecisionEvaluation.objects.filter(instance_id=control.source,
            account_login=control.account_login, server_name=control.server_name,
            symbol=control.symbol, features__strategy_setup="BREAKOUT_RETEST",
            created_at__gte=start, created_at__lte=end).order_by("-created_at", "-pk")
        seen = set()
        rows = []
        counts = Counter()
        geometry = Counter()
        current_hashes = code_checksums()
        for row in qs.iterator(chunk_size=50):
            f = row.features
            bar = (f.get("market_snapshot") or {}).get("bar_time")
            if bar is None:
                counts["MISSING_BAR_TIME_EVALUATION"] += 1
                continue
            if bar in seen:
                continue
            seen.add(bar)
            stage = (f.get("stages") or {}).get("opportunities") or {}
            item = {"bar_time": bar, "evaluation_id": row.pk,
                    "live_reason": row.rationale_code, "live_opportunity_reason": stage.get("reason"),
                    "live_approved": stage.get("approved"), "live_checks": stage.get("checks"),
                    "live_regime": stage.get("regime"), "live_score": stage.get("score")}
            rows.append(item)
            evidence = f.get("input_evidence") or {}
            policy = f.get("effective_policy") or {}
            try:
                issues = quality_issues(evidence, row.created_at)
                if issues or not policy:
                    item["status"] = "EVIDENCE_UNAVAILABLE_OR_INVALID"
                    item["issues"] = issues + ([] if policy else ["POLICY_MISSING"])
                else:
                    hashes = evidence.get("source_sha256") or {}
                    relevant = {k:v for k,v in current_hashes.items() if k.startswith("ramon_pipeline/signalflow/")}
                    item["signalflow_hash_match"] = bool(relevant) and all(hashes.get(k)==v for k,v in relevant.items()) and all(k in relevant for k in hashes if k.startswith("ramon_pipeline/signalflow/"))
                    cfg = OpportunityConfig(**policy["opportunities"])
                    raw = evidence["inputs"]["bars"]
                    detector = OpportunityDetector(config=cfg, minimum_score=policy["minimum_score"])
                    detector.minimum_score = policy["minimum_score"]
                    detector.trading_settings = policy["trading_settings"]
                    replay = detector.evaluate_candidates({"bars": raw, "symbol": control.symbol,
                        "timeframe": "M15", "last_bar_closed": True})
                    candidate = next((x for x in replay if x.get("setup_name")=="breakout_retest"), None)
                    item["replay_opportunity"] = candidate
                    item["status"] = ("MATCH" if candidate.get("reason")==stage.get("reason")
                        and candidate.get("approved")==stage.get("approved") else "DIFFERENT") if candidate else "REPLAY_SETUP_MISSING"
                    if not item["signalflow_hash_match"]:
                        item["status"] = "CODE_VERSION_UNVERIFIED"
                    bars = _parse_bars(raw, cfg)
                    ind = _compute_indicators(bars, cfg)
                    regime = _classify_regime(bars, ind, len(bars.close)-1, cfg)
                    item["geometry_regime"] = regime.label
                    item["geometry"] = {}
                    for side, sign in (("BUY", 1), ("SELL", -1)):
                        attempts = trace_geometry(bars, ind, cfg, sign)
                        item["geometry"][side] = attempts
                        for attempt in attempts:
                            geometry[attempt["failure"]] += 1
                            for retest in attempt.get("retests", []):
                                geometry[retest["failure"]] += 1
            except Exception as exc:
                item["status"] = "REPLAY_OR_GEOMETRY_ERROR"
                item["error"] = f"{type(exc).__name__}: {exc}"
            counts[item["status"]] += 1
        report = {"start_utc": start, "end_utc": end, "distinct_bars": len(seen),
            "comparison_counts": dict(counts), "geometry_attempt_counts_both_directions": dict(geometry),
            "candles": list(reversed(rows)),
            "limitations": ["Latest recorded evaluation per candle only.",
                "Geometry scans both directions even when upstream regime gates reject; not trade signals.",
                "Opportunity replay only; no entry timing, risk, broker fill or research simulator parity.",
                "Forecast inputs and persistent deduplication state are not reconstructed.",
                "Code hashes compare current signalflow files only.",
                "No historical or holdout data is modified."]}
        self.stdout.write(json.dumps(report, indent=2, default=str))
