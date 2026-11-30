# Ramon M15 profitability research — 2026-11-30

Status: PROPOSED / BLOCKED pending November M1 reconciliation and independent input audit. No live changes, no December holdout access.

## M1 evidence (user supplied local run)
Revision 7407997a8dd4f59adcf2cb6a02a32caeff8dd4a6.
CSV SHA256 c18f599a657d5dcad53bf3a9c8bcfebd09fc3a9a0055d099f33d3d2c30e1fa83.
Original runner SHA256 553a3b423be36869b576f96acb49a95621a5724e477864549a12afaf5e20b6ba.
Detector SHA256 127a94ea5caab365c8b611eb58c628abed3048fd9a986682aebe751ad6ebd222.
Audit runner SHA256 57611a44fd14293c56ff930842f411b6f5c356229e887be62851051e2670a4d7.
MT5 loader SHA256 f8a3389e14df8a23260c333bd1b8b378786b2d21cd12f6d1c9323abce3b51ade.
Both replay hashes d84e57c007c9115c86bcef65a2df7bed3f872ad6959585b670d6b6d2cbb6f691.
1067 trades; gross -5627; costs 59290; net -64917 points; PF 0.675.
10000 UTC entry-day bootstrap draws, seed 42. Gross mean -5.27 CI [-28.13,18.81]; net mean -60.84 CI [-83.65,-36.81]; net R mean -0.149 CI [-0.187,-0.110]. Average cost 55.57 points. Spread 43285; slippage 10670; commission 5335.
Preceding-close sensitivity net -65132 points. Provisional STOP_ENTRY_TUNING, not final broker-validated rejection. The 16–24 UTC descriptive subgroup was not profitable and must not be selected retrospectively.

## Separate M15 experiment
Goal: average net monthly 50 account cents from 1000 cents (5%), aspirational, not a guarantee or fitting objective. First candidate: existing M15 Trend Pullback detector with frozen settings. No parameter sweep. Breakout Retest is a separate future hypothesis, not a fallback selected from the same validation results.

Before any run record full git revision, dirty-source hashes, detector/preset/input hashes, account unit and contract specifications, UTC mapping and gaps. Verify minimum lot fits risk; reject rather than round upward. Use historical variable spread and conservative calibrated slippage, commissions and swaps; label quote proxies. Never use December data for development or validation.

Proposed chronological split: 2024-01-24 through 2025-12-31 development; 2026-01-01 through 2026-11-20 pre-December historical evaluation. These periods have already been examined in earlier research and are not independent holdout. Warmup from earlier allowed bars only. Freeze all definitions before running. Record any overlap with earlier experiments. Run twice with identical output hashes.

Report trade count, monthly account-unit P&L and returns including zero-trade months, gross and net expectancy and 10000 day-block intervals, profit factor, maximum equity and closed drawdown, concentration of winners, size rejections and 1.5x cost stress. Simulate starting balance 1000 account cents with 0.5% target risk per trade and a hard 1% ceiling; max portfolio risk 2%. No leverage or volume increases to achieve target. Validate contract and account-unit conversion before interpreting money. If minimum lot does not fit, report infeasible.

Proposed screening criteria: >=100 trades across at least 6 months, positive lower 95% net expectancy bound at base and 1.5x costs, PF >=1.3 at base, drawdown <=10%, positive net excluding largest five winners. Monthly 5% is a separate feasibility target, not a reason to relax criteria. No candidate selected merely because it has the highest historical P&L. No tuning on evaluation period. No December access without explicit separate authorization and preregistered one-candidate gate. Shadow first; no orders or live changes from this protocol.

## Blockers
November reconciliation remains approximate until actual historical bid/ask or ticks and historical contract values are supplied; M1 development A/C comparison not completed. New diagnostic has not yet been executed against local database. M15 study is preregistered, not executed. Exact M15 source/preset hashes, cost assumptions and account unit verification must be recorded before execution.
