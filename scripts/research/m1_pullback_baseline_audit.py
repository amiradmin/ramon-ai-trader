"""Offline follow-up to the frozen May–June M1 pullback study.

Run from repository root with PYTHONPATH=backend/django_bridge.
Requires the original local scalp_breakout_study.py and its frozen CSV.
Does not read the database or import any broker execution code.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import median
import subprocess

FIELDS = ("gross_points", "net_points", "net_r")
ORIGINAL = "553a3b423be36869b576f96acb49a95621a5724e477864549a12afaf5e20b6ba"
DETECTOR = "127a94ea5caab365c8b611eb58c628abed3048fd9a986682aebe751ad6ebd222"


def digest(path):
    with path.open("rb") as stream:
        from hashlib import file_digest
        return file_digest(stream, "sha256").hexdigest()


def bootstrap(trades, days, draws=10000, seed=42):
    days = list(days)
    if draws < 10000 or not days or not trades:
        raise ValueError("Need trades, day coverage and at least 10000 draws")
    blocks = {d: [0, 0., 0., 0.] for d in days}
    for t in trades:
        b = blocks[t["entry_time"] // 86400]
        b[0] += 1
        for i, key in enumerate(FIELDS, 1):
            b[i] += t[key]
    rng = Random(seed)
    values = list(blocks.values())
    results = [[] for _ in FIELDS]
    for _ in range(draws):
        sample = rng.choices(values, k=len(values))
        n = sum(b[0] for b in sample)
        if n:
            for i, result in enumerate(results, 1):
                result.append(sum(b[i] for b in sample) / n)
    output = {}
    for key, result in zip(FIELDS, results):
        result.sort()
        output[key] = dict(mean=sum(t[key] for t in trades)/len(trades),
                           ci95=[result[int(.025*(len(result)-1))],
                                 result[int(.975*(len(result)-1))]],
                           nonempty_draws=len(result))
    return output


def metrics(trades, days):
    if not trades:
        return {"trades": 0}
    net = [t["net_points"] for t in trades]
    cost = sum(t["modeled_cost_points"] for t in trades)
    # Frozen baseline: 5 points per side and 5 round-trip commission.
    slip = 10 * len(trades)
    commission = 5 * len(trades)
    spread = cost - slip - commission
    current = peak = dd = 0.
    for p in net:
        current += p
        peak = max(peak, current)
        dd = max(dd, peak-current)
    loss = -sum(p for p in net if p < 0)
    gross = sum(t["gross_points"] for t in trades)
    return dict(trades=len(trades), gross_points=gross, net_points=sum(net),
        cost_points=cost, average_cost=cost/len(trades),
        cost_breakdown=dict(spread=spread, slippage=slip, commission=commission),
        cost_shares={k:v/cost for k,v in dict(spread=spread, slippage=slip, commission=commission).items()},
        cost_to_gross_mean=cost/gross if gross > 0 else None,
        win_rate=sum(p>0 for p in net)/len(net),
        profit_factor=sum(p for p in net if p>0)/loss if loss else None,
        closed_drawdown_points=dd, bootstrap=bootstrap(trades, days))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("output", type=Path, help="New directory for report files")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    original = Path(__file__).with_name("scalp_breakout_study.py")
    detector = root/"backend/django_bridge/ramon_pipeline/signalflow/scalping.py"
    if digest(original) != ORIGINAL or digest(detector) != DETECTOR:
        raise ValueError("Frozen source mismatch; do not silently substitute")
    import scalp_breakout_study as study
    # The original loader verifies the exact pre-December export checksum.
    m1, m5 = study.load_bars(args.csv)
    signals = list(study.opportunities(m1, m5, 1))
    first = study.replay(m1, signals, 0., .20, 1)[0]
    second = study.replay(m1, list(study.opportunities(m1,m5,1)), 0., .20, 1)[0]
    def fingerprint(rows):
        return sha256(json.dumps(rows, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if fingerprint(first) != fingerprint(second):
        raise ValueError("Nondeterministic replay")
    if len(first) != 1067 or abs(sum(t["net_points"] for t in first)+64917)>0.01:
        raise ValueError("Original baseline failed reproduction")
    alt = study.replay(m1, signals, 0., .20, 1, deadline_close=True)[0]
    if [(t["entry_time"], t["exit_bar_time"], t["result"]) for t in first] != [(t["entry_time"], t["exit_bar_time"], t["result"]) for t in alt]:
        raise ValueError("Sensitivity changed trade paths")
    overall = metrics(first, study.DAYS)
    interval = overall["bootstrap"]["gross_points"]["ci95"]
    provisional = interval[0] <= 0 <= interval[1] < overall["average_cost"]
    mid = median(t["atr"] for t in first)
    groups = defaultdict(list)
    for t in first:
        groups["UTC_%02d" % (t["entry_time"]//3600%24//8*8)].append(t)
        groups["ATR_lower" if t["atr"]<mid else "ATR_upper"].append(t)
    report = dict(status="BASELINE_ONLY_NOT_BROKER_VALIDATED",
        date=datetime.now(timezone.utc).date().isoformat(),
        revision=subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip(),
        hashes=dict(csv=study.CHECKSUM, original=ORIGINAL, detector=DETECTOR,
                    runner=digest(Path(__file__)), mt5_export=digest(root/"backend/django_bridge/ea_bridge/mt5_export.py")),
        replay_hashes=[fingerprint(first),fingerprint(second)], bootstrap_draws=10000,
        seed=42, day_assignment="UTC entry date", original_entry="next M1 open plus spread and modeled slippage",
        original_net_points=-64917, overall=overall, preceding_close_sensitivity=metrics(alt,study.DAYS),
        descriptive_groups={k:metrics(v,study.DAYS) for k,v in sorted(groups.items())},
        provisional_decision="STOP_ENTRY_TUNING" if provisional else "INCONCLUSIVE",
        limitations=["M1 bid OHLC and exported spread are proxies, not ticks",
          "Entry A/C and broker reconciliation not completed",
          "No final Step 5 decision until replay validation",
          "No December holdout or live settings accessed"])
    args.output.mkdir(parents=True, exist_ok=False)
    stem="m1-pullback-baseline-"+report["date"]
    (args.output/(stem+".json")).write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    (args.output/(stem+".md")).write_text("# M1 Pullback baseline audit\n\n"
        +"Provisional only; no broker validation.\n\n"
        +"Revision: "+report["revision"]+"\n\n"
        +"Decision: "+report["provisional_decision"]+"\n\n"
        +"Full results and hashes:\n\n"
        +"```json\n"+json.dumps(report,indent=2,allow_nan=False)+"\n```\n")
    print(json.dumps(report,indent=2,allow_nan=False))


if __name__ == "__main__":
    main()
