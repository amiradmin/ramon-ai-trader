"""V16 research-only Range Edge Fade detector.

This module is deliberately isolated from production configuration. The V16
candidate requires distinct boundary-reaction clusters and a low-efficiency,
unbroken prior range before applying the existing rejection-candle rules.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence


def _distinct_touch_count(values: Sequence[float], boundary: float, tolerance: float,
                          *, upper: bool, separation_bars: int) -> int:
    """Count separated reaction episodes, not adjacent candles at one touch."""
    events = [
        i for i, value in enumerate(values)
        if (value >= boundary - tolerance if upper else value <= boundary + tolerance)
    ]
    clusters: list[int] = []
    for index in events:
        if not clusters or index - clusters[-1] > separation_bars:
            clusters.append(index)
    return len(clusters)


def detect_range_edge_fade_v16(
    times: Sequence[float], opens: Sequence[float], highs: Sequence[float],
    lows: Sequence[float], closes: Sequence[float], atr: float,
    cfg: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return a V16 research candidate or None; all range evidence is prior-bar only."""
    lookback = int(cfg["lookback_bars"])
    separation = int(cfg.get("touch_separation_bars", 3))
    if (lookback < 8 or separation < 1 or len(closes) <= lookback
            or not all(len(x) == len(closes) for x in (times, opens, highs, lows))
            or not math.isfinite(atr) or atr <= 0):
        return None

    t = len(closes) - 1
    prior_highs = highs[t-lookback:t]
    prior_lows = lows[t-lookback:t]
    prior_closes = closes[t-lookback:t]
    prior_times = times[t-lookback:t]
    if not all(math.isfinite(float(x)) for seq in
               (prior_highs, prior_lows, prior_closes, prior_times) for x in seq):
        return None
    if not all(math.isfinite(float(x)) for x in (opens[t], highs[t], lows[t], closes[t])):
        return None
    if any(h < l for h, l in zip(prior_highs, prior_lows)) or highs[t] < lows[t]:
        return None
    if any(b <= a for a, b in zip(prior_times, prior_times[1:])):
        return None

    top, bottom = max(prior_highs), min(prior_lows)
    width = top - bottom
    width_atr = width / atr
    if not float(cfg["minimum_range_width_atr"]) <= width_atr <= float(cfg["maximum_range_width_atr"]):
        return None

    breakout_tolerance = float(cfg.get("breakout_tolerance_atr", 0.10)) * atr
    if any(close > top + breakout_tolerance or close < bottom - breakout_tolerance
           for close in prior_closes):
        return None

    path = sum(abs(b-a) for a, b in zip(prior_closes, prior_closes[1:]))
    efficiency = abs(prior_closes[-1] - prior_closes[0]) / path if path > 0 else 0.0
    if efficiency > float(cfg.get("maximum_directional_efficiency", 0.35)):
        return None

    tolerance = float(cfg["boundary_touch_tolerance_atr"]) * atr
    upper_touches = _distinct_touch_count(
        prior_highs, top, tolerance, upper=True, separation_bars=separation
    )
    lower_touches = _distinct_touch_count(
        prior_lows, bottom, tolerance, upper=False, separation_bars=separation
    )
    minimum_touches = int(cfg["minimum_boundary_touches"])
    if upper_touches < minimum_touches or lower_touches < minimum_touches:
        return None

    span = max(highs[t] - lows[t], 1e-12)
    upper_wick = highs[t] - max(opens[t], closes[t])
    lower_wick = min(opens[t], closes[t]) - lows[t]
    upper_ratio, lower_ratio = upper_wick / span, lower_wick / span
    close_location = (closes[t] - lows[t]) / span
    edge = float(cfg["edge_buffer_atr"]) * atr
    min_reentry = float(cfg["minimum_close_reentry_atr"]) * atr
    min_wick = float(cfg["minimum_rejection_wick_ratio"])

    if (highs[t] >= top - edge and top - closes[t] >= min_reentry
            and upper_ratio >= min_wick
            and close_location <= float(cfg["maximum_sell_close_location"])):
        score = 0.55 + 0.15 * min(1.0, upper_ratio) + 0.10 * min(
            1.0, (top - closes[t]) / max(edge, atr * 0.01)
        )
        return {
            "type": "RANGE_EDGE_FADE", "side": "SELL", "range_high": top,
            "range_low": bottom, "range_width_atr": round(width_atr, 3),
            "boundary_touches": {"upper": upper_touches, "lower": lower_touches},
            "close_location": round(close_location, 3),
            "invalidation_price": highs[t], "score": min(0.90, score),
            "research_variant": "V16_DISTINCT_TOUCH_EFFICIENCY",
            "range_efficiency": round(efficiency, 4),
        }

    if (lows[t] <= bottom + edge and closes[t] - bottom >= min_reentry
            and lower_ratio >= min_wick
            and close_location >= float(cfg["minimum_buy_close_location"])):
        score = 0.55 + 0.15 * min(1.0, lower_ratio) + 0.10 * min(
            1.0, (closes[t] - bottom) / max(edge, atr * 0.01)
        )
        return {
            "type": "RANGE_EDGE_FADE", "side": "BUY", "range_high": top,
            "range_low": bottom, "range_width_atr": round(width_atr, 3),
            "boundary_touches": {"upper": upper_touches, "lower": lower_touches},
            "close_location": round(close_location, 3),
            "invalidation_price": lows[t], "score": min(0.90, score),
            "research_variant": "V16_DISTINCT_TOUCH_EFFICIENCY",
            "range_efficiency": round(efficiency, 4),
        }
    return None
