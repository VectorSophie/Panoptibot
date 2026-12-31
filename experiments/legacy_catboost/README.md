# Legacy CatBoost ranker (v1), reference only

Moved here from `panoptibot/ml/` and never imported by the bot. It is kept as the reference when new rankers are
evaluated. It still imports v1 modules (`panoptibot.bot.config` fields that no longer exist), so it must be adapted
before it runs. Known v1 issues: future-information leakage in `dataset_builder.py`, no validation split in
`trainer.py`, train/inference feature skew in `recommender.py`, and a 4-row synthetic bootstrap fallback.
