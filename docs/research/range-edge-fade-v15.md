# V15 — RANGE_EDGE_FADE one-factor detector study

Status: fixed-policy descriptive research only. This experiment cannot promote
or enable a live strategy.

## Motivation

The prior V10 Range Edge Fade evaluation was inconclusive:
- `range_baseline`: 29 closed trades, below the 30-trade minimum, net -27.28.
- `range_body`: 4 closed trades, net +14.89, far too few trades for inference.
- The report carried a historical data-quality warning.

The body-confirmation candidate's four trades do not establish an edge. V15
therefore preserves the existing detector and tests bounded, predeclared,
one-factor changes to its range construction and rejection requirements.

## Fixed candidates

All candidates use XAUUSD_l M15, 0.5% isolated research risk, assumed spread
42 points, and the same replay costs, data source, chronological windows and
legacy fill model.

| Candidate | Single change from baseline |
|---|---|
| `range_baseline` | Existing detector settings |
| `range_lookback24` | Range lookback 32 -> 24 bars |
| `range_lookback48` | Range lookback 32 -> 48 bars |
| `range_one_touch` | Minimum boundary touches 2 -> 1 |
| `range_wick45` | Minimum rejection wick ratio 0.35 -> 0.45 |
| `range_reentry10` | Minimum close re-entry 0.05 -> 0.10 ATR |
| `range_edge30` | Edge buffer 0.20 -> 0.30 ATR |

No candidate changes more than one detector parameter. V15 does not add
session filters, side filters, regime classifiers or optimize stops/targets.
Those would confound the initial detector-quality test.

## Run

```bash
docker compose exec django python manage.py evaluate_research_v8 \
  --suite v15 --candidate-prefix range_ \
  --source litefinance-mt5-live-export-20261122 \
  --symbol XAUUSD_l \
  --start 2024-02-01 --end 2026-11-20 \
  --balance 1024.6 --point 0.01 --tick-size 0.01 --tick-value 1 \
  --volume-min 0.01 --volume-step 0.01 --volume-max 100 \
  --slippage-points 5 --commission-per-lot 5 \
  --window-days 90 --minimum-trades 30 \
  > range-edge-fade-v15.json
```

The command writes JSON to stdout and progress to stderr. Keep the report
outside the sealed holdout area and do not commit generated data files.

## Evaluation

Review each window and the summary, including closed trades, net gain,
expectancy, profit factor, maximum closed drawdown, losing streaks, minimum
volume rejections, history fingerprint and data-quality warnings. Do not treat
missing/under-sampled windows as zero return or success.

A candidate with fewer than 30 trades overall or inadequate trades in most
windows is inconclusive, regardless of positive P&L. A candidate must show
positive net expectancy after all assumed costs, acceptable drawdown and
repeatability across multiple chronological periods before a fresh,
untouched validation design is considered.

## Limitations

This reuses dates previously examined by earlier research and is not fresh
out-of-sample validation. The evaluator resets balances/positions per window;
it is not continuous portfolio simulation. It uses fixed assumed costs and
legacy replay fills; OHLC execution cannot reproduce broker tick fills exactly.
Historical data gaps remain a material limitation. No live settings, strategy
permissions, orders, EA code or sealed holdout are changed.
