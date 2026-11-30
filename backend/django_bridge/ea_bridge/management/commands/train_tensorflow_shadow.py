"""Offline TensorFlow challenger; no order or control writes."""
import json
from collections import defaultdict
from django.core.management.base import BaseCommand, CommandError
from ea_bridge.management.commands.train_replay_shadow import _find_job, _historical_bars
from ea_bridge.replay_ml import replay_training_rows


def partition(rows, closes):
    times = sorted({r[0] for r in rows})
    if len(times) < 100:
        raise ValueError("Need at least 100 distinct signal times")
    a, b = times[int(.6 * len(times))], times[int(.8 * len(times))]
    groups = [[], [], []]
    for ts, features, r in rows:
        key = (ts, features["tag_setup_type"], features["tag_side"])
        end = closes[key].pop(0)
        if end < ts:
            raise ValueError("Invalid close time")
        idx = 0 if ts < a else 1 if ts < b else 2
        if (idx == 0 and end >= a) or (idx == 1 and end >= b):
            continue
        groups[idx].append((features, int(r > 0)))
    for group, minimum in zip(groups, (200, 50, 50)):
        if len(group) < minimum or min(sum(y == c for _, y in group) for c in (0, 1)) < 10:
            raise ValueError("Insufficient independent labeled trades or class diversity")
    return groups


class Command(BaseCommand):
    help = "Compare a small TensorFlow classifier with Random Forest on an offline replay."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="XAUUSD_l")
        parser.add_argument("--job-id")

    def handle(self, *args, **opts):
        try:
            import tensorflow as tf
            import numpy as np
            from sklearn.feature_extraction import DictVectorizer
            from sklearn.ensemble import RandomForestClassifier
            from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
            report = _find_job(opts["job_id"], opts["symbol"])["result"]
            if report.get("mode") != "ISOLATED_STRATEGY_RESEARCH_ESTIMATE" or report.get("timeframe") != "M15":
                raise ValueError("Original isolated M15 replay required")
            rows = replay_training_rows(report, _historical_bars(report))
            closes = defaultdict(list)
            for strategy in report["strategies"]:
                for trade in strategy["trades"]:
                    if trade.get("reason") in ("STOP", "TARGET"):
                        key = (int(trade["signal_at"]), str(strategy["setup"]), str(trade["side"]))
                        closes[key].append(int(trade["closed_at"]))
            if any(len(v) != 1 for v in closes.values()):
                raise ValueError("Ambiguous duplicate replay trade identity")
            train, val, test = partition(rows, closes)
            vec = DictVectorizer(sparse=False)
            x = vec.fit_transform([f for f, _ in train]).astype("float32")
            xv, xt = [vec.transform([f for f, _ in g]).astype("float32") for g in (val, test)]
            y, yv, yt = [np.array([v for _, v in g]) for g in (train, val, test)]
            tf.keras.utils.set_random_seed(42)
            norm = tf.keras.layers.Normalization()
            norm.adapt(x)
            model = tf.keras.Sequential([tf.keras.Input(shape=(x.shape[1],)), norm,
                tf.keras.layers.Dense(32, activation="relu", kernel_regularizer=tf.keras.regularizers.l2(.001)),
                tf.keras.layers.Dense(16, activation="relu"), tf.keras.layers.Dense(1, activation="sigmoid")])
            model.compile(optimizer="adam", loss="binary_crossentropy")
            ds = tf.data.Dataset.from_tensor_slices((x, y)).shuffle(len(y), seed=42).batch(32).prefetch(tf.data.AUTOTUNE)
            model.fit(ds, validation_data=(xv, yv), epochs=50, verbose=0,
                      callbacks=[tf.keras.callbacks.EarlyStopping(patience=5, restore_best_weights=True)])
            rf = RandomForestClassifier(n_estimators=160, min_samples_leaf=4, max_features=.8, random_state=42, n_jobs=1)
            rf.fit(x, y)
            def metrics(p):
                return dict(brier=float(brier_score_loss(yt, p)), log_loss=float(log_loss(yt, p)),
                            auc=float(roc_auc_score(yt, p)))
            neural = metrics(model.predict(xt, verbose=0).ravel())
            forest = metrics(rf.predict_proba(xt)[:, 1])
            prior = metrics(np.full(len(yt), y.mean()))
            self.stdout.write(json.dumps(dict(mode="OFFLINE_RESEARCH_ONLY", source="SIMULATED_REPLAY",
                history_fingerprint=report["data_quality"]["history_fingerprint"],
                counts=[len(train), len(val), len(test)], tensorflow=neural, random_forest=forest,
                constant=prior, beats_baselines=all(neural[k] < min(forest[k], prior[k]) for k in ("brier", "log_loss")),
                live_authority=False), indent=2, allow_nan=False))
        except (ImportError, ValueError, KeyError, IndexError) as exc:
            raise CommandError(str(exc)) from exc
