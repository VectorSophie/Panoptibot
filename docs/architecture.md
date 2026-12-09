# Architecture

How Panoptibot is put together: v1 as it stands on this branch, and the 2.0 foundation that replaces it. The
binding design is [spec 1](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md); this page is the map.

## Repository layout

| Path | What it is |
|---|---|
| `panoptibot/` | The bot: runtime code only. |
| `scripts/` | Command-line entry points (`panoptibot-doctor` and others in `pyproject.toml`). |
| `tests/` | Unit tests (`python -m unittest`). |
| `experiments/` | Research and legacy models, never imported by `panoptibot/` (created in plan task 1). |
| `deploy/` | Host-side units and scripts. |
| `dev/` | Developer checks: `check.sh` (everything), `check-links.py`. |
| `docs/` | This documentation, the [specs and plans](superpowers/), the [devlog](DEVLOG.md). |
| `assets/brand/` | The logo. |

Runtime state stays out of the repository: `.env`, `logs/`, `models/`, database volumes, backups, trained
weights and any Discord export. `.gitignore` and the sdist allowlist in `pyproject.toml` enforce this, and
`dev/check.sh` fails if the package picks any of it up.

## v1 (on this branch until plan task 1)

Discord events go to handlers in `panoptibot/events/`, which write to Neo4j (`panoptibot/graph/`) and append JSONL
logs. Admin slash commands query Neo4j and reply privately; `/summary` ranks messages with a CatBoost model trained
from feedback logs (`panoptibot/ml/`). Copycat (`panoptibot/copycat/`) answered mentions for away members through a
local LM Studio model. Everything is wired through `ServiceContainer` in `panoptibot/bot/context.py`.

Its failure mode is the reason for 2.0: the bot needed Neo4j at startup, Neo4j stopped, and the bot stayed down
from 2026-08-27 with no alert, while log retention deleted the only other record.

## 2.0 foundation (spec 1)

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
  views. The `panoptibot_ml` role can read nothing else.
- **It never goes down silently.** The bot starts without its databases and retries. It writes a heartbeat every
  60 s; the reconciler beats per page. A watchdog on the GPU host posts to the admin channel when a heartbeat is
  stale, errors spike, or the database is unreachable. Postgres is dumped nightly and copied to the GPU host.

Commands after spec 1: `/health` (admins), `/privacy show | optout | optin`, `/help`.

## Analysis and models (spec 2, not yet specified)

The decisions spec 2 starts from are in
[spec 1, section 11](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md#11-carried-into-spec-2-decided-2026-12-09-binding-input):
the conversation episode as the unit of analysis, a small number of strong models compared as candidates
(embeddings, reranking, multilabel classification, a contextual Transformer ranker), chronological evaluation,
and heavy work on the GPU host. Methods, model inventory and evaluation records will get their own pages when
there is something measured to put on them.
