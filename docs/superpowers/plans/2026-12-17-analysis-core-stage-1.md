# Analysis core, stage 1: store, roles, privacy propagation

Implementation plan for stage 1 of [spec 2](../specs/2026-12-17-panoptibot-2-analysis-core-design.md). Executed
inline on 2026-12-17, one commit per task. The code is in those commits. This file records the order, the
interfaces later stages rely on, and how each task was checked.

**Goal:** the analysis store exists, only the GPU-host role can write it, and every change that takes a message out
of `v_messages` removes or invalidates what was derived from it.

**Architecture:** one migration (`003_analysis.sql`) holds the schema, guards and triggers, so the rules are
enforced in Postgres for every client. The bot drains the vector purge queue. The GPU host gets a run store and an
entry point that later stages fill in.

## Global constraints

- Database tests use a scratch Postgres (`TEST_DATABASE_URL`), never production. On the bot host production owns
  `127.0.0.1:5432`, so tests use a throwaway container on another port.
- No analysis table holds message text. Analysis code reads only `v_messages`, `v_reactions`, `v_members`.
- Runtime code never imports `experiments/`. Synthetic test data is labelled as such.
- Run `dev/check.sh` before each commit, and keep mechanical and behavioural changes in separate commits.

## Tasks

### 1. Schema, guards and privacy triggers

- Files: `panoptibot/db/migrations/003_analysis.sql`, `tests/test_analysis_privacy.py`.
- Produces:
  - the tables and views of spec 2, section 4.1;
  - `analysis.lock_sources(bigint[]) -> bigint[]`, which share-locks the source messages in id order and returns
    the visible ones;
  - `analysis.forget(bigint[], keep_membership boolean)`;
  - the triggers on `public.messages`;
  - the `analysis` heartbeat trigger on `analysis.runs`.
- Checks:
  - deletion, opt-out, scope removal, channel deletion and edit, each against a seeded conversation;
  - an unchanged replay changes nothing;
  - the insert and text guards;
  - both race orders with two connections;
  - no deadlock between a text write and a deletion;
  - the heartbeat on `ok` only;
  - `reply_links`;
  - the column classification test.

### 2. Writer role

- Commits: a mechanical extraction of `_ensure_login_with_views` in `panoptibot/db/roles.py`, then
  `ensure_analysis_role(conn, password, *, role="panoptibot_analysis")`.
- Files: `scripts/init_db.py` (`ANALYSIS_DB_PASSWORD`), `.env.example`, `tests/test_analysis_role.py`.
- Checks:
  - it reads the views and cannot read raw tables, `heartbeat` or the purge queue;
  - it can write analysis tables and call `lock_sources`;
  - its corrections are always `proposed`/`audit`;
  - it cannot truncate, drop, alter, create, call `forget`, or write `messages` or `heartbeat`;
  - running it twice is idempotent.

### 3. Run store and entry point

- Files: `panoptibot/analysis/store.py`, `scripts/analysis.py` (`panoptibot-analysis check | nightly`),
  `pyproject.toml`, `.gitignore` (`.env.*`), `tests/test_analysis_store.py`.
- Produces:
  - `begin_run(conn, kind, *, config) -> int`;
  - `finish_run(conn, run_id, *, ok, counts=None, resources=None, error=None)`;
  - `lock_sources(conn, ids) -> list[int]`;
  - `code_version() -> str`.
- Checks:
  - a failed run records the error type and does not beat;
  - `nightly` under the analysis role records an empty run and beats;
  - `check` passes for the role and flags the owner.

### 4. Bot side

- Files: `panoptibot/analysis/vectors.py`, `panoptibot/bot/runtime.py` (5-minute purge loop),
  `panoptibot/commands/health.py`, `panoptibot/ops/watchdog.py`, plus tests in `test_analysis_vectors.py`,
  `test_commands.py` and `test_watchdog.py`.
- Produces:
  - `delete_points(url, api_key, ids)`, where a missing collection counts as deleted;
  - `drain_vector_purge(db, delete) -> int`;
  - `purge_queue_length(conn) -> int`.
- Checks:
  - a failed delete keeps the queue intact;
  - batches drain in order;
  - `/health` lines;
  - the watchdog checks analysis staleness (26 hours) only after a first beat;
  - a one-off run against a scratch Qdrant: a missing collection is a no-op, only the queued points go, and a
    wrong key raises.

### 5. Policy text and living docs

- Files: `panoptibot/scope/policy.py` (a "Derived data" line in `/privacy show`), `docs/privacy.md`,
  `docs/architecture.md`, `docs/deploy.md` (an analysis store section, written but not yet run), `README.md`,
  `docs/DEVLOG.md`, `CLAUDE.md`.

## Exit (spec 2, section 12)

Met in tests:

- an empty run is recorded and beats;
- deletion, withholding, scope removal and edits remove or invalidate derived rows and queue the vector;
- the insert guard holds under the race;
- the role has exactly the section 4.2 privileges, except `EXECUTE` on `analysis.apply_correction`, which comes with
  that function in stage 3.

Deployment follows the deploy runbook's analysis store section, once the admins approve it.
