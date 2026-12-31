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
| `docs/` | This documentation, the [specs and plans](superpowers/), the [devlog](devlog.md). |
| `assets/brand/` | The logo. |

Runtime state stays out of the repository: `.env`, `logs/`, `models/`, database volumes, backups, trained
weights and any Discord export. `.gitignore` and the sdist allowlist in `pyproject.toml` enforce this, and
`dev/check.sh` fails if the package picks any of it up.

## v1 (retired)

v1 is gone from this branch and remains on `master`. What it was and why it was retired is in the
[devlog](devlog.md#2026-08-27-down).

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

## Analysis core (spec 2, stages 1 to 4 implemented)

[Spec 2](superpowers/specs/2026-12-17-panoptibot-2-analysis-core-design.md) turns observations into a conversation
graph kept as revisable analytical state. Implemented so far:

- **The `analysis` schema** (migrations 003 to 006): runs with provenance, per-container cursors (phase A from the
  seam forward, phase B for older history), conversations, assignments with structured evidence and flags,
  lineage, subtopics, relations, audits, corrections and the vector purge queue. No table holds message text.
  Explicit replies are not copied: the `reply_links` view joins `v_messages.reply_to_id` to the current assignments.
- **The `panoptibot_analysis` role** for the GPU host: reads the three views, writes analysis tables, may only
  propose corrections, and cannot see raw tables, `heartbeat` or the purge queue.
- **Privacy propagation in the database.** Statement-level triggers on `messages` call `analysis.forget` in the
  same transaction as a deletion, withholding or scope removal (and invalidate on edits). Insert guards lock the
  source messages (`analysis.lock_sources`), so a message deleted while the pipeline computes is never written.
  The bot drains the purge queue into Qdrant every 5 minutes.
- **The pipeline** (stage 2, `panoptibot-analysis` on the GPU host). Per container, in message order, the Qwen4
  assigner (`assign.py`, the spike's DLA+SC with conversation memory) puts each message into a conversation or
  starts one, committing each decision with the cursor. `nightly` reconciles late and edited messages of the last
  30 days and continues started containers; `backfill` starts containers and walks phase A, phase B and the seam;
  `rebuild` reassigns a range with stable-id inheritance and lineage, leaving pinned assignments alone. The derive
  steps (`derive.py`) then embed messages into Qdrant, compute subtopics and relations, and write grounded titles
  for conversations marked `text_stale`; the GPU part runs as its own gpuq job. `stats` prints counts.
- **Relations** (`relations.py`). Shared participants within a week, content similarity and explicit
  cross-conversation replies only nominate candidates (at most three per conversation, replies always). Qwen4 judges
  each one and must cite messages on both sides for `continues` (resumes the discussion), `references` (points back
  to something specific) or `recurring_topic` (same subject, independently); otherwise a similar pair stays
  `similar` and anything else is dropped. A conversation can have no relations. Explicit replies between
  conversations stay observations in `reply_links`.
- **Corrections** (`analysis.apply_correction`, `corrections.py`, `/corrections`). Merge, split, move, relate,
  unrelate and keep name message ids, pin the assignments they touch and write lineage; every run reapplies
  accepted corrections, so they survive reruns and rebuilds. Only admins accept; the GPU-host role proposes.
- **Audit** (`audit.py`, weekly). GLM-5.3, not the assigning model, judges subtopic boundaries of conversations of
  150+ messages and same-channel `continues` pairs under six hours apart, with the spike's judge prompt. It writes
  audits and proposed splits or merges; nothing changes until an admin accepts.
- **`/recall`** (`recall.py`, `/recall`). The query is embedded by the same model on the GPU host (CPU, through an
  SSH sidecar), Qdrant returns nearest messages filtered by channel and date, hits are grouped by their current
  conversation or subtopic, and cards quote members live from `v_messages`, with jump links and related
  conversations. Ordered by similarity only.
- **Health.** A finished run beats the `analysis` heartbeat through a trigger; `/health` and the watchdog read it.

Modules: `panoptibot/analysis/` (`store.py` runs and locking, `assign.py`, `llm.py`, `pipeline.py`, `derive.py`,
`relations.py`, `audit.py`, `corrections.py`, `recall.py`, `embed.py`, `vectors.py`), `panoptibot/commands/`
(`corrections.py`, `recall.py`), `scripts/analysis.py`. GPU dependencies are the optional extra `analysis`.
The spike code in `experiments/disentangle/` stays separate and is never imported by runtime code.

## Analytical products (spec 3 first part and spec 2 products, private drafts, 2026-12-27)

`panoptibot/observer/` runs on the GPU host and writes private files only (`OBSERVER_DIR`, 0700/0600). Nothing is
posted to Discord.

- `facts.py` loads the history once from the views (message metadata and text, reactions, names, mentions,
  `v_channels`). It computes weekly facts deterministically, each with the values a writer may state, its evidence
  ids and its method. Incidents are conversations of the graph, or level-1 subtopics of large ones.
- `lore.py`: terms per week over the whole history. Rise is the Poisson surprise under the rate the server's past
  predicts, with a wordfreq prior. Specificity separates the server's own expressions from everyone's words. Each
  term has a lifecycle as of any week, adoption order and likely borrowing (exposure). `lore_report.py` is the
  Lore Evolution report.
- `editor.py`: candidates, the local model's sensitivity screen, its entertainment read, and provisional selection.
  `writer.py`: the narrator and the verifier (numbers, quotations, names, style). `render.py`: charts, Discord
  messages, the review page. `issue.py`: build, the private store, review actions, and the privacy re-check that
  withdraws sections whose evidence left the views.
- `chronicle.py`: prominence at the time against later significance as of a date, sleepers, expression births, and
  snapshots that show how interpretations changed.
- `atlas.py`: the monthly reply and mention network, and observed behaviour per member with sample sizes.

Commands: `panoptibot-analysis observer build|drop|regenerate|edit|approve|refresh`, `lore`, `chronicle`, `atlas`.
Design: [the Weekly Observer](superpowers/specs/2026-12-27-weekly-observer-design.md). Model program:
[proposals](superpowers/plans/2026-12-27-model-program-proposals.md).
