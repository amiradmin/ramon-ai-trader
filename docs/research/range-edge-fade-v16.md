# V16 — RANGE_EDGE_FADE structural detector audit

Status: isolated research only. V16 does not change the live strategy, live configuration, risk limits, execution permissions, or EA behavior.

## Why V16 follows V15

V15's best candidate (`range_edge30`) still lost $2.91 across 12 independent 90-day windows, generated 33 closed trades, and had zero windows meeting the 30-trade minimum. The other V15 candidates were also net negative. V15 therefore does not establish an edge and its best relative candidate is not a promotion candidate.

V15's generic `AWAITING_RANGE_EDGE_FADE` rejection also combines several independent conditions. V16 starts by improving the quality of the range itself, rather than widening entry thresholds to create more trades.

## V16 detector hypothesis

The existing detector counts every candle near a boundary as a touch. A cluster of adjacent candles can therefore look like multiple reactions to one test. V16 adds two structural requirements in a separate research-only detector:

1. **Distinct boundary reactions:** upper and lower boundary touches must form separate episodes, with a configurable bar separation. Consecutive candles testing the same edge count as one episode.
2. **Range integrity:** prior closes must remain inside the established range, and directional efficiency (absolute net close displacement divided by total absolute close-to-close movement) must be at or below 0.35.

After those checks, V16 retains the existing edge probe, rejection wick, minimum re-entry and close-location requirements. It uses only completed bars; the signal candle is excluded from range construction and touch counting.

## Scope and safeguards

- Candidate identifier: `V16_DISTINCT_TOUCH_EFFICIENCY`.
- Research candidate only; not enabled by `trading_config.json`.
- Same XAUUSD_l M15 history, spread assumptions, 0.5% isolated research risk, stop/target policy, costs and chronological windows as V15.
- Keep the V15 baseline as the comparator.
- No parameter fitting, no risk increase, no live promotion.
- Do not interpret low trade count as success. Report per-window trades, expectancy, profit factor, drawdown, losing streak, minimum-volume rejects, range-width/efficiency and history-gap warnings.
- Historical gaps and the existing OHLC stop-first fill model remain limitations.

## Run and review

Run the focused detector unit tests first:

```bash
docker compose exec django python manage.py test \
  ramon_pipeline.signalflow.test_range_edge_fade_research \
  ea_bridge.test_research_v8
```

Then run the fixed V16 comparison over the same V15 dates and costs:

```bash
docker compose exec django python manage.py evaluate_research_v8 \
  --suite v16 --candidate-prefix range_ \
  --source litefinance-mt5-live-export-20261122 \
  --symbol XAUUSD_l \
  --start 2024-02-01 --end 2026-11-20 \
  --balance 1024.6 --point 0.01 --tick-size 0.01 --tick-value 1 \
  --volume-min 0.01 --volume-step 0.01 --volume-max 100 \
  --slippage-points 5 --commission-per-lot 5 \
  --window-days 90 --minimum-trades 30 \
  > range-edge-fade-v16.json
```

Preserve the full JSON output as a research artifact, outside the sealed holdout area. A result is descriptive only; if it is promising, design a fresh, untouched chronological holdout before considering any promotion.

## Explicit non-goals

V16 does not relax the RANGING regime gate, spread checks, quote freshness, entry timing, stop distance, reward/risk, minimum lot sizing, or account risk. It does not add session/side filters and does not change the live worker.
