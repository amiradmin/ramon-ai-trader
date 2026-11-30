# M1 Pullback replay validation — 2026-11-30

Status: BLOCKED_INPUTS; no experiment results claimed.
Starting Git revision: 092fb4ec057bfcc4050c61f0845e706938392a48.
Input hashes: unavailable; must be recorded before running. December holdout must remain sealed.

## Objective
Research a net monthly target of 50 account cents on 1000 account cents (5%), not a guarantee or optimization objective. Proposed constraints: 10% drawdown, 0.5–1% risk per trade, 2% portfolio risk, profit factor >=1.3, stress at 1.5x costs. These are research criteria only, not live settings.

## Baseline (user supplied, not independently verified)
17 November trades: broker -6.96; actual-entry replay -8.02; next-minute replay -15.25. Both matched 16/17 reasons; eight five-minute exits one candle late.
May–June: 1067 trades; gross -5627 points; costs 59290; net -64917. No breakout filter qualified.
Original entry model unknown.

## Protocol
1. Locate original replay implementation and exact development inputs. Record workspace revision and SHA-256 of each permitted input; never read December data. Preserve baseline outputs.
2. Compare A signal bid/ask plus modeled slippage; B next-minute open with exported spread; C signal bid/ask plus signed real-fill slippage (buy: fill minus ask; sell: bid minus fill, divided by point). Report all 17 values, mean, median, range; C sensitivity at zero, mean and twice mean. Compare per-trade broker net and aggregate for 17 trades; report gross, costs, net, net R for development. Do not select by in-sample return.
3. Build eight EXPERT exit rows with command time, M5 close, broker exit, containing M1 candle, original and corrected replay times. Correct boundary once: M5 close equals next M1 open; verify against actual timestamps. Long exits bid, short exits ask; prefer tick quotes, flag M1 approximations. Reconstruct implied exit from broker net minus signed commission and swap, divided by volume and point value, then apply side and point size to entry price. Before rerun freeze tolerance in points = median absolute signed entry slippage + half median exported spread, convert to account units per trade. Require 17/17 reasons, 8/8 candles, majority implied prices within spread and report all P&L exceptions; fail before development if unresolved.
4. Keep detector, stops, targets and filters unchanged. Run corrected development twice; compare deterministic output hashes. Report overall and session counts, gross, spread, slippage, commission, net, net R/trade, win rate, profit factor and max drawdown. Avoid double counting bid/ask costs. Identify any changes to trade count.
5. Day-block bootstrap (>=10000 draws, fixed recorded seed, resample entire calendar days, including no-trade days in coverage; pool trades within each draw). Report mean and percentile 95% intervals for gross/net points and net R per trade; average cost and cost breakdown. Cost/gross ratio only meaningful for positive gross mean. Session and ATR analyses descriptive only.
6. Apply decision rule below before any holdout access. Separately compare M5 exit with fixed stop/target on identical entries; report paired results.
7. Save dated Markdown and JSON with revision, input hashes, all tables and assumptions. No fabricated numbers. No live orders, policy edits, deployment or settings changes.

## Frozen decision rule
- Gross CI includes zero and upper bound below average cost: stop entry tuning; retire or preregister materially different strategy. If gross CI entirely nonpositive, also stop (conservative extension).
- Gross CI clearly positive and net mean negative: preregister one cost/session filter family with at most three fixed thresholds on development, at most one candidate for holdout.
- Net CI lower bound positive: preregister holdout success criteria including positive lower bound, 1.5x costs, winner concentration and sufficient retained trades.
- Other cases: inconclusive; no holdout access (conservative extension).
December stays sealed until a qualifying candidate exists; one evaluation only. Shadow first, then minimum size only with predeclared rollback. No parameters adjusted mid-test.

## Blockers
The separate lab repository was not accessible and the exact replay implementation and inputs were not established. No timing fix, calibration, reruns or bootstrap have been performed. This document is a preregistration, not a completed research report.
