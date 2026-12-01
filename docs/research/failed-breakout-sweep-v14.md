# V14 — Failed Breakout Sweep side-filter study

Status: fixed-policy, descriptive research only. This experiment is not a strategy
promotion and cannot authorize broker orders.

## Why this experiment exists

The attached V13 report evaluates the LiteFinance M15 source
`litefinance-mt5-live-export-20261122` / `XAUUSD_l` through 2026-11-20.
Its two Failed Breakout Sweep candidates were both negative across all 12
chronological windows:

| Candidate | Closed trades | Profitable windows | Summed independent-window P&L | Worst closed drawdown |
|---|---:|---:|---:|---:|
| V13 baseline | 884 | 0 / 12 | -671.57 | 14.74% |
| V13 transition | 912 | 0 / 12 | -689.28 | 15.03% |

The report's final 2026-10-18 to 2026-11-20 window showed BUY at -18.56
across 17 trades and SELL at +7.04 across 7 trades. That is a small,
post-hoc subgroup and not evidence of a stable directional edge. V14 therefore
tests the simplest falsifiable question: does a fixed BUY-only or SELL-only
eligibility rule behave differently from the unchanged all-side baseline when
applied across the same chronological windows? No side is presumed better.

## Fixed candidates

- `sweep_baseline`: existing Failed Breakout Sweep detector; both sides.
- `sweep_buy_only`: same detector and settings; BUY signals only.
- `sweep_sell_only`: same detector and settings; SELL signals only.

Only side eligibility changes. All candidates use M15, 0.5% isolated research
risk, 42 assumed spread points, the same source, same cost assumptions, same
chronological windows and the same replay fills. The filter is applied after
the strategy pipeline approves a signal and before a pending order is created.
Rejected opposite-side signals are counted as `V14_SIDE_NOT_ALLOWED`.

## Run

Run in the existing Django container after pulling this branch:

```bash
docker compose exec django python manage.py evaluate_research_v8 \
  --suite v14 \
  --candidate-prefix sweep_ \
  --source litefinance-mt5-live-export-20261122 \
  --symbol XAUUSD_l \
  --start 2024-02-01 --end 2026-11-20 \
  --balance 1024.6 --point 0.01 --tick-size 0.01 --tick-value 1 \
  --volume-min 0.01 --volume-step 0.01 --volume-max 100 \
  --slippage-points 5 --commission-per-lot 5 \
  --window-days 90 --minimum-trades 30
```

The command emits JSON to stdout. Save it as a local research artifact outside
the sealed holdout area; do not commit generated market data or result files
unless separately reviewed. The history fingerprint is checked for consistency
between candidates within each window.

## Interpretation and safeguards

- This reuses the already-inspected V13 history. It is not untouched out-of-sample
  validation, even if a candidate looks better.
- Do not select a winner from a single recent subgroup. Require adequate trade
  counts, stable performance across multiple chronological windows, net
  expectancy after costs, drawdown and minimum-volume rejection analysis.
- V14 is a one-factor side-eligibility experiment, not a full portfolio replay.
  Each window resets balance and positions; overlapping side-specific
  hypothetical trades are not combined into a tradable portfolio.
- Missing windows are not zero-return windows. Review candle gaps and each
  window's data-quality fingerprint.
- No live strategy, thresholds, permissions, EA source, orders, or holdout data
  are modified by this experiment.
