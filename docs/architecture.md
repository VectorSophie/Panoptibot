# Architecture

How Panoptibot is put together: the 2.0 foundation that replaces v1. The
binding design is [spec 1](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md); this page is the map.

## Repository layout

| Path | What it is |
|---|---|
| `panoptibot/` | The bot: runtime code only. |
| `scripts/` | Command-line entry points (`panoptibot-doctor` and others in `pyproject.toml`). |
| `tests/` | Unit tests (`python -m unittest`). |
| `experiments/` | Research and legacy models, never imported by `panoptibot/` (the legacy CatBoost ranker is in `experiments/legacy_catboost/`). |
| `dev/` | Developer checks: `check.sh` (everything), `check-links.py`. |
| `docs/` | This documentation, the [specs and plans](superpowers/), the [devlog](DEVLOG.md). |
| `assets/brand/` | The logo. |

Runtime state stays out of the repository: `.env`, `logs/`, `models/`, database volumes, backups, trained
weights and any Discord export. `.gitignore` and the sdist allowlist in `pyproject.toml` enforce this, and
`dev/check.sh` fails if the package picks any of it up.

## v1 (retired)

v1 is gone from this branch and remains on `master`. What it was and why it was retired is in the
[devlog](DEVLOG.md#2026-08-27-down).

## 2.0 foundation (spec 1, deployed 2026-12-10)

```mermaid
flowchart TB
  subgraph host[bot host, Docker Compose]
    bot[panoptibot]
    pg[(Postgres 17)]
    qd[(Qdrant)]
  end
  subgraph abs[GPU host, over Tailscale]
    ml[analysis and training, spec 2]
    wd[watchdog, every 5 min]
  end
  discord[Discord] <--> bot
  bot -->|panoptibot_app| pg
  pg -->|panoptibot_ml, v_* views only| ml
  ml --> qd
  pg -->|heartbeat| wd
  wd -->|webhook| discord
```

- **Postgres is the source of truth.** Messages, reactions, members, channels, ingest cursors, heartbeats and
  gate state, with the raw Discord payload kept as JSONB. Numbered SQL migrations, no foreign keys (events arrive
  in any order). A `CHECK` constraint keeps `content` and `raw` NULL unless the message is cleared for content.
- **Qdrant is a derived index.** Provisioned now, filled in spec 2, always rebuildable from Postgres.
- **Ingestion is lossless.** Live handlers write what arrives. The reconciler treats Discord history as the
  durable queue: a resumable full backfill, catch-up after downtime, and a weekly verify that finds deletions and
  edits and fills in content once the gate opens.
- **The privacy gate** (`scope.toml`, `panoptibot/scope/`) is both the published policy and the enforced config.
  See [privacy](privacy.md).
- **One enforcement point.** Everything downstream reads only the `v_messages`, `v_reactions` and `v_members`
  views. The `panoptibot_ml` role can read nothing else except the `heartbeat` table.
- **It never goes down silently.** The bot starts without its databases and retries. It writes a heartbeat every
  60 s; the reconciler beats per page. A watchdog on the GPU host posts to the admin channel when a heartbeat is
  stale, errors spike, or the database is unreachable. Postgres is dumped nightly and copied to the GPU host.

Commands after spec 1: `/health` (admins), `/privacy show | optout | optin`, `/help`.

## Analysis core (spec 2, stage 1 of 4 implemented)

[Spec 2](superpowers/specs/2026-12-17-panoptibot-2-analysis-core-design.md) turns observations into a conversation
graph kept as revisable analytical state. Implemented so far (stage 1, deployed 2026-12-17):

- **The `analysis` schema** (migration 003): runs with provenance, per-container cursors, conversations,
  assignments with structured evidence and flags, lineage, subtopics, relations, audits, corrections and the vector
  purge queue. No table holds message text. Explicit replies are not copied: the `reply_links` view joins
  `v_messages.reply_to_id` to the current assignments.
- **The `panoptibot_analysis` role** for the GPU host: reads the three views, writes analysis tables, may only
  propose corrections, and cannot see raw tables, `heartbeat` or the purge queue.
- **Privacy propagation in the database.** Statement-level triggers on `messages` call `analysis.forget` in the
  same transaction as a deletion, withholding or scope removal (and invalidate on edits). Insert guards lock the
  source messages (`analysis.lock_sources`), so a message deleted while the pipeline computes is never written.
  The bot drains the purge queue into Qdrant every 5 minutes.
- **Health.** A finished run beats the `analysis` heartbeat through a trigger; `/health` and the watchdog read it.
  `panoptibot-analysis` (GPU host) records runs and checks its role; the pipeline stages come in stage 2.

Modules: `panoptibot/analysis/` (`store.py` runs and locking, `vectors.py` Qdrant purge), `scripts/analysis.py`.
The spike code in `experiments/disentangle/` stays separate and is never imported by runtime code.
