# TensorFlow challenger v1

Offline only. No changes to live containers, commands, risk, or strategy settings.
Use a separate Python 3.12 environment with access to the research database and
saved replay files. Install backend/django_bridge/requirements-tensorflow.txt.
From backend/django_bridge run:

    python manage.py train_tensorflow_shadow --symbol XAUUSD_l --job-id JOB_ID

The command compares Dense, Random Forest and constant prior on the same
chronological 60/20/20 partitions, purging unsettled training/validation trades.
It reuses the replay fingerprint and feature contract. Labels are positive R
among STOP/TARGET replay outcomes, not broker-confirmed probabilities.
The minimum sample gates are preliminary, not evidence of generalization.
The command prints JSON only; no model artifact, dashboard or live inference
is installed. Repeated tuning on the test set invalidates independence.
