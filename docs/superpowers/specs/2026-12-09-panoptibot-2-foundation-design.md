# Panoptibot 2.0, spec 1: Foundation

Date: 2026-12-09 · Status: draft for review · Owner: server admins

Panoptibot 2.0 is a **self-hosted cultural observatory and collective memory system** for one
Discord server (a friend group): *Observe* the culture, *Understand* context and change,
*Remember* the community's history.

The work is split into three specs:

1. **Foundation** (this document): revive the bot, retire v1 baggage, new storage, lossless
   ingestion, reliability, and the data-processing scope.
2. **Analysis core:** conversation episodes, Lore Evolution, Chronicle, Culture Atlas, and the
   model program.
3. **Public surface:** Weekly Observer digest, public commands, Recall, Time Capsule, visuals.

## 1. Why

- **The bot has been dead since 2026-08-27 and nobody noticed.** Neo4j was not running
  (`ServiceUnavailable` on `127.0.0.1:7687`), and `setup_hook → ensure_schema()` crashed the
  bot on every start. systemd restarted it 42,587 times.
- **All collected data is gone.** `LOG_RETENTION_DAYS=30` pruned the JSONL event and phrase
  logs once no new events arrived. The corpus is currently empty.
- **v1 had overextended.** Copycat (LLM impersonation, with one admin's name and pronoun hard-coded for every
  user), LLM bond labels, about 13 overlapping commands, and a CatBoost ranker that falls back to
  4 synthetic training rows.

## 2. Goals and non-goals

**Goals**

- Run Postgres (source of truth) and Qdrant (derived index), with lossless ingestion of the
  server's full history and live events.
- Make it impossible to be silently down again: no crashing on a missing dependency, an
  external heartbeat watchdog, and gap repair on recovery.
- Write down the permitted data-processing and training scope, and enforce it in code
  **before any message content is stored or processed.**
- Retire Copycat, Neo4j, the JSONL analytics logs, and the v1 analysis and ML code.

**Non-goals (later specs)**

- Analysis, episodes, embeddings, models and Qdrant collections: spec 2.
- The digest, public commands, visualizations and dashboard: spec 3.
- Media analysis (attachment downloads, pHash, CLIP): parked.

After spec 1 ships, the bot's visible surface is only `/health` and `/privacy`. Everything else
returns in specs 2 and 3, built on real data.

## 3. Retirements

Deleted (git history keeps them):

| Area | Paths |
|---|---|
| Copycat | `panoptibot/copycat/`, `commands/copycat.py`, Copycat settings and tests, `copycat/` data dir |
| LLM labels / LM Studio | `bonds/lm_labels.py`, `copycat/lm_studio.py`, `LM_STUDIO_*` settings |
| Neo4j | `graph/neo4j_client.py`, `graph/graph_queries.py`, `graph/graph_builder.py`, `scripts/init_db.py` (rewritten), `NEO4J_*` settings, `neo4j` dependency |
| v1 analysis commands | `commands/{summary,catchup,stats,influence,emoji_culture,graph,culture,profile,bonds,debug}.py`, the `/s` and `/i` aliases |
| v1 analysis code | `analytics/`, `culture/`, `catchup/`, `bonds/`, `visualization/`, `text/` |
| Presence | `PRESENCE` intent, `bot/session_tracker.py`, `handle_presence_update` |
| JSONL analytics logs | `logs/events`, `logs/phrases`, `logs/ml_feedback`, and `JsonlLogger.event` / `.ml_feedback` (`logs/errors` stays) |
| Docs/deploy | `FEATURE_PLAN.md`, `docs/migration-guide.md`, `deploy/panoptibot.service` and the cleanup timer |
| Model file | `models/panoptibot_ranker.cbm` (trained on bootstrap rows) |

**Moved, not deleted:** `panoptibot/ml/` goes to `experiments/legacy_catboost/` as the legacy
experimental reference that spec 2 compares against. It is never imported by the bot.

The native `neo4j` system service and its data at `/var/lib/neo4j` are left untouched and
unused. They can be removed manually after spec 1 is verified, because the backfill supersedes
anything they contain.

## 4. Deployment

There is a single deployment path: **Docker Compose on the bot host (`<bot-host>`)**. It
replaces both the bare systemd unit and the old compose file.

| Service | Image | Notes |
|---|---|---|
| `postgres` | `postgres:17` (pinned) | Volume `pg-data`. Published on `127.0.0.1` only. |
| `qdrant` | `qdrant/qdrant` (pinned) | Volume `qdrant-data`. API key required. Published on `127.0.0.1` only. |
| `panoptibot` | built from `Dockerfile` | `restart: unless-stopped`. Starts without waiting on the databases (see §6). |

All services use `restart: unless-stopped`, so they come back after a reboot (Docker is
enabled at boot). The GPU host reaches Postgres and Qdrant through `tailscale serve --tcp`, which
forwards tailnet-only TCP to localhost. Nothing binds to a Tailscale IP, so boot order between
Docker and Tailscale cannot break startup. Qdrant is provisioned in spec 1 so the deployment shape is final, but it holds
no collections until spec 2.

**Database roles**

- `panoptibot_app`: read-write, used by the bot.
- `panoptibot_ml`: read-only, and only on the `v_*` views (§7.4). Used from the GPU host over
  Tailscale.

**Backups**

- A nightly `pg_dump -Fc` keeps 14 copies on the bot host, and `rsync` copies them to the GPU host.
- Qdrant is not backed up, because it can always be rebuilt from Postgres.

## 5. Storage: Postgres schema

Migrations are plain numbered SQL files in `panoptibot/db/migrations/NNN_name.sql`, applied in
order by `panoptibot-init-db` and tracked in `schema_migrations`. The driver is `psycopg` 3
(async) with a small connection pool.

```text
channels        id PK, name, kind, parent_id, category_id, in_scope bool, updated_at
members         id PK, display_name, joined_at, left_at, is_bot,
                opted_out_at timestamptz NULL, updated_at
messages        id PK, channel_id, author_id, created_at, edited_at, deleted_at,
                reply_to_id, mention_ids bigint[],
                attachment_meta jsonb, sticker_ids bigint[],
                content text NULL,
                content_state  ('pending' | 'stored' | 'withheld' | 'deleted'),
                source ('live' | 'backfill'), raw jsonb NULL, ingested_at, verified_at
reactions       (message_id, user_id, emoji) PK, reacted_at NULL, removed_at NULL,
                source ('live' | 'backfill')
ingest_cursors  channel_id PK, newest_seen_id, oldest_seen_id, backfill_complete bool,
                last_reconciled_at, last_verified_at
heartbeat       service PK, beat_at, details jsonb
scope_state     version PK, notice_posted_at, content_enabled_at
schema_migrations
```

**Content columns**

- `content` and `raw` are the only columns that hold message content. `raw` stores extra
  Discord fields (embeds, flags, message type) as JSONB, so future features need no schema
  changes.
- A table `CHECK` constraint enforces that `content` and `raw` are NULL unless
  `content_state='stored'`.
- There are no foreign keys: live events and backfill arrive in any order, and the `v_*` views
  do the joins. Threads are rows in `channels` with `parent_id` set.
- Every purge (deletion, opt-out, out of scope) sets **both** to NULL.

**Reaction timestamps**

- `reacted_at` is `NULL` for backfilled reactions, because the Discord API gives no timestamps
  for reactions.
- Only live events set it. Spec 2 must not derive time-based labels from NULL timestamps.

**Upserts**

- Writes are idempotent upserts keyed on Discord IDs, so live ingestion and backfill can
  overlap safely.
- Edits overwrite content and set `edited_at`. Only the latest version is kept.

## 6. Ingestion and reliability

### 6.1 Live ingestion

- Event handlers (message create, edit and delete; reaction add and remove; member join, leave
  and update; channel and thread updates) build rows and upsert them.
- Messages from bots are stored as metadata only (`content_state='withheld'`).
- If Postgres is down, the write is dropped and an error is logged. Nothing crashes. The
  reconciler fills the gap later (§6.2).

### 6.2 Reconciler: Discord is the durable queue

One component, `panoptibot/ingest/reconciler.py`, does all of the following:

- **Backfill:** for each in-scope channel and thread (including archived public threads), walk
  history oldest-first from `oldest_seen_id` until `backfill_complete`. Reactions come from each
  message's reaction user lists, with `reacted_at = NULL`.
- **Catch-up:** on startup, on reconnect after a database outage, and every 30 minutes, fetch
  history after `newest_seen_id` per channel. Downtime loses nothing except reaction timestamps.
- **Verify (weekly):** rescan the full history at low priority. Rows not seen become
  `deleted_at = now()` and `content_state='deleted'`, with content purged. Edits made while the
  bot was down are picked up.
- **Content fill:** when the gate opens, or a member opts back in, a verify pass runs
  immediately. Its upserts fill content for rows in `pending` or `withheld` that are now allowed.

The reconciler respects discord.py's rate-limit handling, records progress after every page so
it can resume, and logs a summary per run.

### 6.3 Never down silently

- **Startup never blocks on a dependency.** A missing database means the bot stays connected
  to Discord, retries the pool with backoff, and reports `degraded` in `/health`.
- **Heartbeat:** the bot upserts `heartbeat('bot')` every 60 seconds. The reconciler upserts
  `heartbeat('reconciler')` after each run.
- **Watchdog on the GPU host:** a systemd timer runs every 5 minutes and reads `heartbeat` as
  `panoptibot_ml`. It posts once per incident to a Discord webhook in the admin channel, plus a
  recovery message, when any of these is true:
  - the bot heartbeat is more than 15 minutes old, or Postgres is unreachable
  - the reconciler heartbeat is more than 2 hours old
  - the bot reports more than 20 errors in the last hour (counted in the heartbeat details)
- This also catches the bot host itself being down. Known limit: if the GPU host is down at the
  same time, no alert fires. A mutual watchdog can be added if that ever matters.
  `# ponytail: single watchdog`.
- **Deletion sync with Qdrant:** Postgres keeps tombstones (`deleted_at`, `content_state`).
  Spec 2's indexer removes vectors for every row that is not `stored` and can rebuild a
  collection from scratch. Postgres is never pruned by a background job.

## 7. Data scope and privacy (the gate)

**No message content is stored or processed until this scope is published and the gate has
opened.**

### 7.1 `scope.toml` is both the policy and the config

`scope.toml` in the repo is the template and read with `tomllib`. `/privacy` renders it for members.
The repo is public, so the deployed scope (real IDs, `approved`) is `scope.local.toml`, gitignored and mounted
into the container (`SCOPE_FILE`). Amended 2026-12-09.

```toml
version = 1
approved = false                      # both admins agree, then set true (gate step 1)
guild_id = 0                          # set at deploy: the one server (validated non-zero at startup)
announce_channel_id = 0               # set at deploy (validated non-zero at startup)
notice_days = 7

[channels]
include = []                          # explicit allowlist of text channels (threads inherit)
exclude_categories = []               # e.g. vent / private categories

[processing]
locations = ["bot-host", "gpu-host"] # Tailscale-only; no third-party APIs
external_apis = false
publish_model_weights = false
```

### 7.2 Policy

- **What is collected:** messages, edits, deletions, reactions, replies, mentions, attachment
  metadata (no downloads), channel and member metadata.
- **Never collected:** DMs, voice, presence, channels outside the allowlist, content from
  opted-out members, content from bots.
- **Where it is processed:** the bot host and the GPU host only, over Tailscale. No external APIs.
  Model weights are downloaded from Hugging Face; nothing is uploaded.
- **Training:** permitted on in-scope, non-opted-out, non-deleted content. Training datasets are
  exported from the `v_*` views and regenerated on every run (no stale copies). Trained weights
  stay private and are never published.
- **Opt-out (`/privacy optout`):**
  - Content and raw data are purged from all of the member's messages (`content_state='withheld'`).
  - Their vectors are removed, and they are excluded from all per-person outputs (awards,
    graph, profiles, digest).
  - Metadata stays only as unattributed aggregate counts.
  - `/privacy optin` restores collection going forward. Content-fill re-fetches past content.
- **Deletion:** a deleted message is purged from Postgres and Qdrant within one verify cycle
  (live deletes immediately).
- **Model weights:** weights already trained are not unlearned. They are replaced at the next
  scheduled retrain, and `/privacy` states this plainly.
- **Retention:** the corpus is kept indefinitely within scope. Error logs are kept for 30 days.

### 7.3 Opening the gate

1. Both admins approve `scope.toml` version N and set `approved = true` in the deployed
   `scope.local.toml` (not committed).
2. The bot posts the rendered policy to `announce_channel_id` and records `notice_posted_at`.
3. After `notice_days`, the bot sets `content_enabled_at`, and the reconciler content fill
   starts.

Before step 3, everything is ingested with `content_state='pending'` and **both `content` and
`raw` set to NULL** (`raw` contains content). Metadata-only backfill and all reliability work can
therefore run early.

Changing the scope bumps `version` and repeats the process. Channels that are removed are
purged immediately.

### 7.4 One enforcement point

Every downstream consumer (spec 2 analysis, the indexer, training exports, spec 3 commands)
reads only these SQL views:

- `v_messages`: in-scope channels, `content_state='stored'`, author not opted out, not deleted.
- `v_reactions` and `v_members`, filtered the same way.

`panoptibot_ml` has `SELECT` on the views only. Raw tables are reachable only through
`panoptibot_app`.

## 8. Commands after spec 1

| Command | Who | Shows |
|---|---|---|
| `/health` | Admins, admin channel | Database and Qdrant status, heartbeat ages, reconciler progress (backfill % per channel), gate state, error count |
| `/privacy` | Everyone | Rendered `scope.toml`, gate state, the member's own opt-out status |
| `/privacy optout` / `optin` | Everyone, for themselves | Toggle with confirmation |

`/help` is rewritten to list only these. The rate limiter and `security.py` stay.

## 9. Settings

- Removed: `NEO4J_*`, `COPYCAT_*`, `LM_STUDIO_*`, `BONDS_*`, `GRAPH_NAME`, `MODEL_PATH`,
  `SUMMARY_LOOKBACK_HOURS`, `TRAINING_LOOKBACK_DAYS`.
- Added: `DATABASE_URL`, `QDRANT_URL`, `QDRANT_API_KEY`, `SCOPE_PATH`, `SERVER_TZ=Asia/Seoul`.
- Fixed constants: `ANALYSIS_WINDOW_DAYS=30` and `RECENT_WINDOW_DAYS=7`, used by specs 2 and 3.
- `LOG_RETENTION_DAYS=30` now applies to error logs only.

## 10. Testing

**Unit tests** (`python -m unittest`, no framework changes):

- Upsert idempotency (live and backfill overlap) and edit overwrite.
- Reconciler cursor logic against a fake channel history: resume mid-backfill, catch-up after a
  gap, and verify marking deletions.
- Scope gate: content stays `pending` before the gate. `include` and `exclude_categories` are
  honored. Removing a channel purges it.
- Opt-out purge: content and raw are NULL, and the member drops out of the `v_*` views.
- Watchdog staleness and once-per-incident alert logic (pure function plus a fake clock).

**Integration test** against the compose Postgres: migrations apply from an empty database, the
views enforce scope, and the `panoptibot_ml` role cannot read raw tables.

**Failure drill** (scripted, run before sign-off):

1. Stop Postgres. Confirm the bot stays up and `/health` shows degraded.
2. Confirm the watchdog alert fires.
3. Post test messages.
4. Start Postgres. Confirm the reconciler ingests the gap and the recovery alert fires.

**Done when:**

- The full history is backfilled for the in-scope channels.
- The failure drill passes.
- The gate has opened under an approved `scope.toml`.
- 7 days of live operation pass with no missed heartbeat alerts.

## 11. Carried into spec 2 (decided 2026-12-09, binding input)

These are recorded here so they aren't lost between specs. They are designed in spec 2, and
every size and model is an experimental candidate, not a predetermined winner.

- **Analysis unit:** Message → Conversation Episode → Community Memory. Flagships are
  Chronicle and Lore Evolution, plus Culture Atlas. Episode is designed first.
- **Fewer, stronger models; quality over size.** The GPU host does heavy batch work, training and
  evaluation. Use quantization and distillation where deployment needs them. Reuse backbones and
  representations wherever possible.
  - Embeddings: Qwen3-Embedding-4B vs BGE-M3.
  - Semantic reranking: Qwen3-Reranker-4B / 8B.
  - Classification: mmBERT vs XLM-RoBERTa-large, as contextual multilabel classification.
  - Ranking: our own contextual Transformer ranker (semantic, temporal and statistical features;
    attention between candidates; multiple ranking objectives; several parameter scales).
  - Ensembles: standalone neural ranker vs pretrained reranker vs their fusion (rank fusion,
    calibrated fusion, learned stacking), and whether CatBoost adds complementary value.
- **No heuristic ranker in production.** Catch-up stays off until a model passes the evaluation
  gate. CatBoost is only the legacy reference in `experiments/legacy_catboost/`. No comparison
  of GBDT libraries.
- **Evaluation:** chronological holdouts, multilingual subsets (about 95% of chat is English,
  with occasional Filipino, Korean and Chinese), hard negatives, ablations, multiple seeds, and
  efficiency benchmarks (CPU and GPU latency, memory).
- **Label constraints from spec 1:**
  - Backfilled reactions have no timestamp.
  - "Inactivity gap" (no messages for at least N hours) is the term, not "away", because
    lurkers read without posting.
  - Training reads only the `v_*` views.
- **Lore statistics:** `wordfreq` is a rarity prior (e.g. weighted log-odds with an informative
  Dirichlet prior), not a reference corpus for G². The server's own past is the comparison for
  trends over time.
