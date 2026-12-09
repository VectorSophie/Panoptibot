# Legacy CatBoost ranker (v1) — reference only

Moved here from `panoptibot/ml/` in Panoptibot 2.0 spec 1. Never imported by the bot.
Spec 2 uses it as the legacy experimental reference when evaluating the new rankers.
It still imports v1 modules (`panoptibot.bot.config` fields that no longer exist), so it
must be adapted by spec 2 before it runs. Known v1 issues: future-information leakage in
`dataset_builder.py`, no validation split in `trainer.py`, train/inference feature skew in
`recommender.py`, and a 4-row synthetic bootstrap fallback.
