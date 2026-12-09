# Panoptibot 2.0 Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bring Panoptibot back from the dead as a reliable, privacy-gated ingestion system. Postgres is the source of truth, a reconciler ingests the full history without loss, an external watchdog sends alerts, and v1 baggage (Copycat, Neo4j, the v1 analysis code) is removed.

**Architecture:** A discord.py bot writes live events into Postgres through idempotent upserts. A reconciler, inside the same process, uses Discord's own history as the durable queue: it backfills, catches up, and verifies deletions and edits. `scope.toml` is both the published privacy policy and the enforced config. A gate keeps message content out of the database until both admins approve and a notice period passes. Downstream consumers (spec 2, the GPU host) read only filtered SQL views. A watchdog on the GPU host reads heartbeat rows over Tailscale and alerts through a Discord webhook.

**Tech Stack:** Python 3.11+, discord.py 2.7, psycopg 3 (async), Postgres 17, Qdrant (provisioned, unused until spec 2), Docker Compose, `uv`, `unittest`, systemd user timers, Tailscale (`tailscale serve --tcp`).

**Spec:** `docs/superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md`

## Global Constraints

- Single server only. All guild-specific values come from `scope.toml`.
- **No message content is stored before the gate opens.** `content` and `raw` stay NULL unless `content_state='stored'`, enforced by a table `CHECK` constraint.
- Downstream readers use only `v_messages`, `v_reactions`, `v_members` and `heartbeat`. The `panoptibot_ml` role can `SELECT` only those.
- The bot never crashes or blocks startup because Postgres or Qdrant is unavailable. It logs the problem and retries.
- Backfilled reactions have `reacted_at = NULL`. Only live events set a reaction timestamp.
- The out-of-scope purge is decided from `scope.toml` and stored channel metadata only, never from whether Discord currently returns a channel.
- `ANALYSIS_WINDOW_DAYS = 30` and `RECENT_WINDOW_DAYS = 7` are module constants in `panoptibot/bot/config.py`.
- `LOG_RETENTION_DAYS=30` applies only to `logs/errors`.
- `scope.toml` invariants: `external_apis = false` and `publish_model_weights = false`. Loading fails otherwise.
- Tests use stdlib `unittest`. Run them with `uv run python -m unittest discover -s tests`. Database tests are skipped unless `TEST_DATABASE_URL` is set.
- There are no foreign keys in the schema. Events arrive in any order, and the views do the joins.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Work on the `panoptibot-2/foundation` branch.

## File Structure

```text
scope.toml                              policy + enforced config (repo root)
docker-compose.yml                      postgres, qdrant, panoptibot
Dockerfile                              bot image
panoptibot/
  bot/config.py                         Settings + window constants            (rewrite, T1)
  bot/logger.py                         error JSONL + error counter            (rewrite, T1/T8)
  bot/context.py                        ServiceContainer                       (rewrite, T1/T7)
  bot/main.py                           discord client wiring                  (rewrite, T1/T7/T8/T9)
  bot/runtime.py                        background loops                       (new, T8)
  bot/doctor.py                         preflight checks                       (extend, T11)
  bot/security.py, rate_limit.py        unchanged
  db/database.py                        per-operation async connections, ping  (new, T2)
  db/migrate.py                         numbered SQL migrations                (new, T2)
  db/roles.py                           panoptibot_ml role + grants            (new, T3)
  db/migrations/001_core.sql            tables                                 (new, T2)
  db/migrations/002_views.sql           v_* views                              (new, T3)
  scope/policy.py                       Scope, load, in-scope, content state, policy text (new, T4)
  scope/gate.py                         gate state machine + DB                (new, T4)
  ingest/facts.py                       plain dataclasses + snowflake_at       (new, T5)
  ingest/store.py                       all ingest SQL                         (new, T5)
  ingest/reconciler.py                  backfill/catch-up/verify               (new, T6)
  ingest/discord_adapter.py             discord.py -> facts, history source    (new, T7)
  ingest/live.py                        live event handlers                    (new, T7)
  ops/heartbeat.py                      heartbeat rows                         (new, T8)
  ops/watchdog.py                       pure alert logic + webhook             (new, T10)
  commands/health.py, privacy.py, help.py                                      (rewrite/new, T9)
scripts/init_db.py, doctor.py, watchdog.py                                     (T3, T11, T10)
deploy/backup.sh + deploy/systemd/*                                            (T10)
docs/deploy.md                          runbook + failure drill                (T11)
experiments/legacy_catboost/            v1 ML, reference only, not imported    (T1)
tests/dbtest.py, tests/factories.py     test helpers                           (T2, T5)
```

---

### Task 1: Retire v1 and reset the bot skeleton

**Files:**
- Delete: `panoptibot/{copycat,graph,analytics,culture,catchup,bonds,visualization,text,events}/`, `panoptibot/commands/{copycat,summary,catchup,stats,influence,emoji_culture,graph,culture,profile,bonds,debug,health}.py`, `panoptibot/bot/session_tracker.py`, `scripts/{cleanup_logs,init_db}.py`, `deploy/`, `FEATURE_PLAN.md`, `docs/migration-guide.md`, `catboost_info/`, `tests/{test_catchup_bullets,test_copycat_core,test_copycat_store,test_culture_memory,test_extractor,test_lm_studio}.py`
- Move: `panoptibot/ml/` → `experiments/legacy_catboost/`, `scripts/train_model.py` and `tests/test_feature_engineering.py` → `experiments/legacy_catboost/`
- Rewrite: `panoptibot/bot/config.py`, `panoptibot/bot/logger.py`, `panoptibot/bot/context.py`, `panoptibot/bot/main.py`, `scripts/doctor.py`
- Modify: `pyproject.toml`, `.gitignore`, `.dockerignore`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `load_settings(*, require_discord: bool = True) -> Settings`
  - `Settings` fields: `discord_token, admin_channel_id, guild_id, database_url, qdrant_url, qdrant_api_key, scope_path, server_tz, logs_dir, log_retention_days, command_rate_limit_count, command_rate_limit_window`
  - Constants `ANALYSIS_WINDOW_DAYS = 30` and `RECENT_WINDOW_DAYS = 7`
  - `JsonlLogger(service_name, base_dir).error(event_name, payload)`
  - `cleanup_old_logs(logs_dir, retention_days) -> int`

- [ ] **Step 1: Remove v1 code and artifacts**

```bash
git rm -r -q panoptibot/copycat panoptibot/graph panoptibot/analytics panoptibot/culture \
  panoptibot/catchup panoptibot/bonds panoptibot/visualization panoptibot/text panoptibot/events
git rm -q panoptibot/commands/{copycat,summary,catchup,stats,influence,emoji_culture,graph,culture,profile,bonds,debug,health}.py
git rm -q panoptibot/bot/session_tracker.py scripts/cleanup_logs.py scripts/init_db.py
git rm -r -q deploy catboost_info FEATURE_PLAN.md docs/migration-guide.md
git rm -q tests/{test_catchup_bullets,test_copycat_core,test_copycat_store,test_culture_memory,test_extractor,test_lm_studio}.py
mkdir -p experiments
git mv panoptibot/ml experiments/legacy_catboost
git mv scripts/train_model.py experiments/legacy_catboost/train_model.py
git mv tests/test_feature_engineering.py experiments/legacy_catboost/test_feature_engineering.py
rm -f models/panoptibot_ranker.cbm
```

- [ ] **Step 2: Mark the legacy directory as reference-only**

Create `experiments/legacy_catboost/README.md`:

```markdown
# Legacy CatBoost ranker (v1) — reference only

Moved here from `panoptibot/ml/` in Panoptibot 2.0 spec 1. Never imported by the bot.
Spec 2 uses it as the legacy experimental reference when evaluating the new rankers.
It still imports v1 modules (`panoptibot.bot.config` fields that no longer exist), so it
must be adapted by spec 2 before it runs. Known v1 issues: future-information leakage in
`dataset_builder.py`, no validation split in `trainer.py`, train/inference feature skew in
`recommender.py`, and a 4-row synthetic bootstrap fallback.
```

- [ ] **Step 3: Write the failing config test**

Create `tests/test_config.py`:

```python
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from panoptibot.bot.config import ANALYSIS_WINDOW_DAYS, RECENT_WINDOW_DAYS, load_settings


class ConfigTest(unittest.TestCase):
    def test_loads_required_and_defaults(self) -> None:
        with TemporaryDirectory() as temp_dir:
            env = {
                "DISCORD_TOKEN": "t",
                "ADMIN_CHANNEL_ID": "42",
                "DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/panoptibot",
                "PANOPTIBOT_HOME": temp_dir,
            }
            with mock.patch.dict(os.environ, env, clear=True), mock.patch(
                "panoptibot.bot.config.load_dotenv"
            ):
                settings = load_settings()

            self.assertEqual(settings.admin_channel_id, 42)
            self.assertIsNone(settings.guild_id)
            self.assertEqual(settings.server_tz, "Asia/Seoul")
            self.assertEqual(settings.qdrant_url, "http://127.0.0.1:6333")
            self.assertTrue((Path(temp_dir) / "logs" / "errors").is_dir())
        self.assertEqual((ANALYSIS_WINDOW_DAYS, RECENT_WINDOW_DAYS), (30, 7))

    def test_missing_database_url_fails(self) -> None:
        with mock.patch.dict(os.environ, {"DISCORD_TOKEN": "t", "ADMIN_CHANNEL_ID": "1"}, clear=True), mock.patch(
            "panoptibot.bot.config.load_dotenv"
        ):
            with self.assertRaisesRegex(RuntimeError, "DATABASE_URL"):
                load_settings()


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 4: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_config.py -v`
Expected: FAIL or ERROR. The old `load_settings` has no `require_discord` behavior and asks for `NEO4J_*`.

- [ ] **Step 5: Rewrite `panoptibot/bot/config.py`**

```python
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv

ANALYSIS_WINDOW_DAYS = 30
RECENT_WINDOW_DAYS = 7


@dataclass(slots=True)
class Settings:
    discord_token: str
    admin_channel_id: int
    guild_id: int | None
    database_url: str
    qdrant_url: str
    qdrant_api_key: str
    scope_path: Path
    server_tz: str
    logs_dir: Path
    log_retention_days: int
    command_rate_limit_count: int
    command_rate_limit_window: int


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def load_settings(*, require_discord: bool = True) -> Settings:
    load_dotenv()
    project_root = Path(__file__).resolve().parents[2]
    data_dir = Path(os.getenv("PANOPTIBOT_HOME", str(project_root))).expanduser().resolve()
    logs_dir = Path(os.getenv("LOGS_DIR", str(data_dir / "logs"))).expanduser().resolve()
    settings = Settings(
        discord_token=_required("DISCORD_TOKEN") if require_discord else os.getenv("DISCORD_TOKEN", ""),
        admin_channel_id=int(_required("ADMIN_CHANNEL_ID"))
        if require_discord
        else int(os.getenv("ADMIN_CHANNEL_ID") or 0),
        guild_id=int(os.getenv("GUILD_ID") or 0) or None,
        database_url=_required("DATABASE_URL"),
        qdrant_url=os.getenv("QDRANT_URL", "http://127.0.0.1:6333"),
        qdrant_api_key=os.getenv("QDRANT_API_KEY", ""),
        scope_path=Path(os.getenv("SCOPE_PATH", str(project_root / "scope.toml"))).expanduser().resolve(),
        server_tz=os.getenv("SERVER_TZ", "Asia/Seoul"),
        logs_dir=logs_dir,
        log_retention_days=int(os.getenv("LOG_RETENTION_DAYS", "30")),
        command_rate_limit_count=int(os.getenv("COMMAND_RATE_LIMIT_COUNT", "4")),
        command_rate_limit_window=int(os.getenv("COMMAND_RATE_LIMIT_WINDOW", "60")),
    )
    (settings.logs_dir / "errors").mkdir(parents=True, exist_ok=True)
    return settings
```

- [ ] **Step 6: Rewrite `panoptibot/bot/logger.py`, `context.py`, `main.py` and `scripts/doctor.py`**

`panoptibot/bot/logger.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
import json


@dataclass(slots=True)
class JsonlLogger:
    service_name: str
    base_dir: Path

    def error(self, event_name: str, payload: dict[str, object]) -> None:
        record = {"service": self.service_name, "event": event_name, **payload}
        target = self.base_dir / "errors" / f"{datetime.now(UTC):%Y-%m-%d}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab") as handle:
            handle.write(json.dumps(record, default=str).encode("utf-8") + b"\n")


def cleanup_old_logs(logs_dir: Path, retention_days: int) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    removed = 0
    for path in logs_dir.rglob("*.jsonl"):
        if datetime.fromtimestamp(path.stat().st_mtime, tz=UTC) < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed
```

`panoptibot/bot/context.py`:

```python
from __future__ import annotations

from dataclasses import dataclass

from panoptibot.bot.config import Settings
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter


@dataclass(slots=True)
class ServiceContainer:
    settings: Settings
    logger: JsonlLogger
    rate_limiter: SlidingWindowRateLimiter
```

`panoptibot/bot/main.py`:

```python
from __future__ import annotations

import discord
from discord import app_commands

from panoptibot.bot.config import load_settings
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.commands import help as help_command


class PanoptibotClient(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        settings = load_settings()
        self.services = ServiceContainer(
            settings=settings,
            logger=JsonlLogger(service_name="panoptibot", base_dir=settings.logs_dir),
            rate_limiter=SlidingWindowRateLimiter(
                limit=settings.command_rate_limit_count,
                window_seconds=settings.command_rate_limit_window,
            ),
        )

    async def setup_hook(self) -> None:
        help_command.register(self.tree, self.services)
        await self._sync_commands()

    async def _sync_commands(self) -> None:
        guild_id = self.services.settings.guild_id
        if guild_id is None:
            await self.tree.sync()
            return
        guild = discord.Object(id=guild_id)
        existing = list(self.tree.get_commands())
        self.tree.clear_commands(guild=None)
        await self.tree.sync()
        for command in existing:
            self.tree.add_command(command)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)


def run() -> None:
    client = PanoptibotClient()
    client.run(client.services.settings.discord_token, log_handler=None)


if __name__ == "__main__":
    run()
```

`scripts/doctor.py`:

```python
from panoptibot.bot.config import load_settings
from panoptibot.bot.doctor import check_writable_directory


def main() -> None:
    settings = load_settings(require_discord=False)
    results = [check_writable_directory("logs_dir", settings.logs_dir)]
    for result in results:
        print(f"{result.name}: {'ok' if result.ok else 'failed'} {result.detail}")
    if not all(result.ok for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
```

- [ ] **Step 7: Update dependencies, scripts and ignore files**

```bash
uv remove neo4j catboost matplotlib Pillow orjson networkx
uv add --group experiments catboost
```

In `pyproject.toml`, set `description = "Self-hosted cultural observatory and collective memory for one Discord server"`. Replace `[project.scripts]` with:

```toml
[project.scripts]
panoptibot = "panoptibot.bot.main:run"
panoptibot-doctor = "scripts.doctor:main"
```

Append to `.gitignore` and `.dockerignore`:

```text
catboost_info/
backups/
```

- [ ] **Step 8: Run the full suite and compile check**

Run: `uv run python -m unittest discover -s tests -v && uv run python -m compileall -q panoptibot scripts`
Expected: `test_config`, `test_doctor` and `test_rate_limit` PASS, and compileall prints nothing.

- [ ] **Step 9: Commit**

```bash
git add -A
git commit -m "refactor: retire Copycat, Neo4j and v1 analysis; reset bot skeleton

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Postgres and Qdrant via Compose, database access, core schema

**Files:**
- Rewrite: `docker-compose.yml`
- Create: `panoptibot/db/__init__.py` (empty), `panoptibot/db/database.py`, `panoptibot/db/migrate.py`, `panoptibot/db/migrations/001_core.sql`, `tests/dbtest.py`, `tests/test_db.py`
- Modify: `.env` (local only, never committed): add `POSTGRES_PASSWORD`, `QDRANT_API_KEY`, `DATABASE_URL`

**Interfaces:**
- Produces:
  - `Database(url: str, connect_timeout: int = 5)`
    - `.connection()`: async context manager yielding `psycopg.AsyncConnection`. Commits on success, rolls back on error.
    - `async .ping() -> float | None`: milliseconds, or None if unreachable.
  - `async apply_migrations(conn) -> list[str]`: applies pending files; `conn` must be autocommit.
  - Test helpers in `tests/dbtest.py`: `requires_db` (decorator), `fresh_database()` (async context manager yielding a migrated database URL), `TEST_URL`.

- [ ] **Step 1: Write `docker-compose.yml`**

```yaml
services:
  postgres:
    image: postgres:17
    restart: unless-stopped
    environment:
      POSTGRES_USER: panoptibot_app
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}
      POSTGRES_DB: panoptibot
    ports:
      - "127.0.0.1:5432:5432"
    volumes:
      - pg-data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U panoptibot_app -d panoptibot"]
      interval: 10s
      timeout: 5s
      retries: 5

  qdrant:
    image: qdrant/qdrant:v1.13.2
    restart: unless-stopped
    environment:
      QDRANT__SERVICE__API_KEY: ${QDRANT_API_KEY:?set QDRANT_API_KEY in .env}
    ports:
      - "127.0.0.1:6333:6333"
    volumes:
      - qdrant-data:/qdrant/storage

  panoptibot:
    build: .
    restart: unless-stopped
    env_file: .env
    environment:
      DATABASE_URL: postgresql://panoptibot_app:${POSTGRES_PASSWORD}@postgres:5432/panoptibot
      QDRANT_URL: http://qdrant:6333
      PANOPTIBOT_HOME: /data
      LOGS_DIR: /data/logs
      SCOPE_PATH: /app/scope.toml
    volumes:
      - panoptibot-data:/data
      - ./scope.toml:/app/scope.toml:ro

volumes:
  pg-data:
  qdrant-data:
  panoptibot-data:
```

Add these to the local `.env`. Generate the passwords with `openssl rand -hex 24`, and never commit them:

```text
POSTGRES_PASSWORD=<generated>
QDRANT_API_KEY=<generated>
DATABASE_URL=postgresql://panoptibot_app:<POSTGRES_PASSWORD>@127.0.0.1:5432/panoptibot
```

Run: `docker compose up -d postgres qdrant && docker compose ps`
Expected: `postgres` is healthy after about 10 seconds, and `qdrant` is running.

- [ ] **Step 2: Add the psycopg dependency**

Run: `uv add "psycopg[binary]>=3.2,<4"`
Expected: `pyproject.toml` and `uv.lock` updated.

- [ ] **Step 3: Write the test helpers `tests/dbtest.py`**

```python
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator
from uuid import uuid4
import os
import unittest

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from panoptibot.db.migrate import apply_migrations

TEST_URL = os.getenv("TEST_DATABASE_URL", "")
requires_db = unittest.skipUnless(TEST_URL, "TEST_DATABASE_URL not set")


@asynccontextmanager
async def fresh_database() -> AsyncIterator[str]:
    name = f"pb_test_{uuid4().hex[:12]}"
    async with await psycopg.AsyncConnection.connect(TEST_URL, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = make_conninfo(TEST_URL, dbname=name)
    try:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            await apply_migrations(conn)
        yield url
    finally:
        async with await psycopg.AsyncConnection.connect(TEST_URL, autocommit=True) as admin:
            await admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )
```

To run the database tests locally:
`export TEST_DATABASE_URL="postgresql://panoptibot_app:<POSTGRES_PASSWORD>@127.0.0.1:5432/postgres"`

- [ ] **Step 4: Write the failing tests `tests/test_db.py`**

```python
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.db.database import Database
from panoptibot.db.migrate import apply_migrations


class DatabasePingTest(unittest.IsolatedAsyncioTestCase):
    async def test_ping_returns_none_when_unreachable(self) -> None:
        db = Database("postgresql://nobody:x@127.0.0.1:1/none", connect_timeout=1)
        self.assertIsNone(await db.ping())


@requires_db
class MigrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_migrations_are_idempotent_and_ping_works(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                self.assertEqual(await apply_migrations(conn), [])
            self.assertIsNotNone(await Database(url).ping())

    async def test_content_only_allowed_when_stored(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                with self.assertRaises(psycopg.errors.CheckViolation):
                    await conn.execute(
                        "INSERT INTO messages (id, channel_id, author_id, created_at, content,"
                        " content_state, source) VALUES (1, 1, 1, now(), 'hi', 'pending', 'live')"
                    )
                await conn.execute(
                    "INSERT INTO messages (id, channel_id, author_id, created_at, content,"
                    " content_state, source) VALUES (2, 1, 1, now(), 'hi', 'stored', 'live')"
                )

    async def test_connection_rolls_back_on_error(self) -> None:
        async with fresh_database() as url:
            db = Database(url)
            with self.assertRaises(RuntimeError):
                async with db.connection() as conn:
                    await conn.execute("INSERT INTO heartbeat (service, beat_at) VALUES ('x', now())")
                    raise RuntimeError("boom")
            async with db.connection() as conn:
                row = await (await conn.execute("SELECT count(*) FROM heartbeat")).fetchone()
            self.assertEqual(row[0], 0)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 5: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_db.py -v`
Expected: ERROR, `ModuleNotFoundError: No module named 'panoptibot.db'`.

- [ ] **Step 6: Implement `panoptibot/db/database.py`**

```python
from __future__ import annotations

from contextlib import asynccontextmanager
from time import monotonic
from typing import AsyncIterator

import psycopg


class Database:
    """One short-lived connection per operation.

    # ponytail: no pool; per-operation connects are a few ms locally and make DB outages
    # trivially survivable. Switch to psycopg_pool if event volume ever makes this hot.
    """

    def __init__(self, url: str, connect_timeout: int = 5) -> None:
        self.url = url
        self.connect_timeout = connect_timeout

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection]:
        async with await psycopg.AsyncConnection.connect(
            self.url, connect_timeout=self.connect_timeout
        ) as conn:
            yield conn

    async def ping(self) -> float | None:
        started = monotonic()
        try:
            async with self.connection() as conn:
                await conn.execute("SELECT 1")
        except (psycopg.Error, OSError):
            return None
        return (monotonic() - started) * 1000
```

- [ ] **Step 7: Implement `panoptibot/db/migrate.py`**

```python
from __future__ import annotations

from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


async def apply_migrations(conn: psycopg.AsyncConnection) -> list[str]:
    """Apply pending migrations in name order. `conn` must be in autocommit mode."""
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    rows = await (await conn.execute("SELECT name FROM schema_migrations")).fetchall()
    applied = {row[0] for row in rows}
    newly_applied: list[str] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name in applied:
            continue
        async with conn.transaction():
            await conn.execute(path.read_text(encoding="utf-8"))
            await conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
        newly_applied.append(path.name)
    return newly_applied
```

- [ ] **Step 8: Write `panoptibot/db/migrations/001_core.sql`**

```sql
CREATE TABLE channels (
    id          bigint PRIMARY KEY,
    name        text NOT NULL,
    kind        text NOT NULL,
    parent_id   bigint,
    category_id bigint,
    in_scope    boolean NOT NULL DEFAULT false,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE members (
    id           bigint PRIMARY KEY,
    display_name text NOT NULL,
    is_bot       boolean NOT NULL DEFAULT false,
    joined_at    timestamptz,
    left_at      timestamptz,
    opted_out_at timestamptz,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
    id              bigint PRIMARY KEY,
    channel_id      bigint NOT NULL,
    author_id       bigint NOT NULL,
    created_at      timestamptz NOT NULL,
    edited_at       timestamptz,
    deleted_at      timestamptz,
    reply_to_id     bigint,
    mention_ids     bigint[] NOT NULL DEFAULT '{}',
    attachment_meta jsonb NOT NULL DEFAULT '[]',
    sticker_ids     bigint[] NOT NULL DEFAULT '{}',
    content         text,
    content_state   text NOT NULL CHECK (content_state IN ('pending', 'stored', 'withheld', 'deleted')),
    raw             jsonb,
    source          text NOT NULL CHECK (source IN ('live', 'backfill')),
    ingested_at     timestamptz NOT NULL DEFAULT now(),
    verified_at     timestamptz,
    CONSTRAINT content_only_when_stored
        CHECK (content_state = 'stored' OR (content IS NULL AND raw IS NULL))
);
CREATE INDEX messages_channel_created ON messages (channel_id, created_at);
CREATE INDEX messages_author ON messages (author_id);

CREATE TABLE reactions (
    message_id bigint NOT NULL,
    user_id    bigint NOT NULL,
    emoji      text NOT NULL,
    reacted_at timestamptz,
    removed_at timestamptz,
    source     text NOT NULL CHECK (source IN ('live', 'backfill')),
    PRIMARY KEY (message_id, user_id, emoji)
);

CREATE TABLE ingest_cursors (
    channel_id         bigint PRIMARY KEY,
    newest_seen_id     bigint,
    oldest_seen_id     bigint,
    backfill_complete  boolean NOT NULL DEFAULT false,
    last_reconciled_at timestamptz,
    last_verified_at   timestamptz
);

CREATE TABLE heartbeat (
    service text PRIMARY KEY,
    beat_at timestamptz NOT NULL,
    details jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE scope_state (
    version            integer PRIMARY KEY,
    notice_posted_at   timestamptz,
    content_enabled_at timestamptz
);
```

- [ ] **Step 9: Run the tests to verify they pass**

Run: `uv run python -m unittest tests/test_db.py -v`
Expected: 4 tests PASS with `TEST_DATABASE_URL` exported. Without it, 1 PASS and 3 skipped.

- [ ] **Step 10: Commit**

```bash
git add docker-compose.yml pyproject.toml uv.lock panoptibot/db tests/dbtest.py tests/test_db.py
git commit -m "feat: Postgres/Qdrant compose, per-operation DB access, core schema

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Filtered views, the read-only ML role, `panoptibot-init-db`

**Files:**
- Create: `panoptibot/db/migrations/002_views.sql`, `panoptibot/db/roles.py`, `scripts/init_db.py`, `tests/test_db_views.py`
- Modify: `pyproject.toml` (`[project.scripts]`)

**Interfaces:**
- Consumes: `fresh_database`, `requires_db` (T2)
- Produces:
  - Views `v_members(id, display_name, joined_at, left_at)`
  - `v_messages(id, channel_id, author_id, created_at, edited_at, reply_to_id, mention_ids, attachment_meta, sticker_ids, content, raw)`
  - `v_reactions(message_id, user_id, emoji, reacted_at, source)`
  - `async ensure_ml_role(conn, password: str) -> None`
  - `ML_ROLE = "panoptibot_ml"`

- [ ] **Step 1: Write the failing tests `tests/test_db_views.py`**

```python
import unittest

import psycopg
from psycopg.conninfo import make_conninfo

from dbtest import fresh_database, requires_db
from panoptibot.db.roles import ML_ROLE, ensure_ml_role

SEED = """
INSERT INTO channels (id, name, kind, in_scope) VALUES (1, 'general', 'TextChannel', true),
                                                     (2, 'vent', 'TextChannel', false);
INSERT INTO members (id, display_name, is_bot, opted_out_at) VALUES
    (10, 'alice', false, NULL), (11, 'bob', false, now()), (12, 'botty', true, NULL);
INSERT INTO messages (id, channel_id, author_id, created_at, content, content_state, source, deleted_at) VALUES
    (100, 1, 10, now(), 'visible', 'stored', 'live', NULL),
    (101, 2, 10, now(), 'other channel', 'stored', 'live', NULL),
    (102, 1, 11, now(), NULL, 'withheld', 'live', NULL),
    (103, 1, 10, now(), NULL, 'deleted', 'live', now()),
    (104, 1, 10, now(), NULL, 'pending', 'live', NULL),
    (105, 1, 12, now(), NULL, 'withheld', 'live', NULL);
INSERT INTO reactions (message_id, user_id, emoji, source, removed_at) VALUES
    (100, 10, 'A', 'live', NULL), (100, 11, 'A', 'live', NULL),
    (100, 10, 'B', 'live', now()), (101, 10, 'A', 'live', NULL);
"""


@requires_db
class ViewsTest(unittest.IsolatedAsyncioTestCase):
    async def test_views_filter_scope_optout_deleted_pending_and_bots(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(SEED)
                messages = await (await conn.execute("SELECT id FROM v_messages ORDER BY id")).fetchall()
                reactions = await (
                    await conn.execute("SELECT message_id, user_id, emoji FROM v_reactions")
                ).fetchall()
                members = await (await conn.execute("SELECT id FROM v_members ORDER BY id")).fetchall()
        self.assertEqual(messages, [(100,)])
        self.assertEqual(reactions, [(100, 10, "A")])
        self.assertEqual(members, [(10,)])

    async def test_ml_role_reads_views_and_heartbeat_but_not_tables(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await ensure_ml_role(conn, "test-ml-password")
                await ensure_ml_role(conn, "test-ml-password")  # idempotent
            ml_url = make_conninfo(url, user=ML_ROLE, password="test-ml-password")
            async with await psycopg.AsyncConnection.connect(ml_url, autocommit=True) as ml:
                await ml.execute("SELECT * FROM v_messages")
                await ml.execute("SELECT * FROM heartbeat")
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    await ml.execute("SELECT * FROM messages")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_db_views.py -v`
Expected: ERROR, `No module named 'panoptibot.db.roles'`.

- [ ] **Step 3: Write `panoptibot/db/migrations/002_views.sql`**

```sql
CREATE VIEW v_members AS
SELECT id, display_name, joined_at, left_at
FROM members
WHERE opted_out_at IS NULL AND NOT is_bot;

CREATE VIEW v_messages AS
SELECT m.id, m.channel_id, m.author_id, m.created_at, m.edited_at, m.reply_to_id,
       m.mention_ids, m.attachment_meta, m.sticker_ids, m.content, m.raw
FROM messages m
JOIN channels c ON c.id = m.channel_id
JOIN v_members u ON u.id = m.author_id
WHERE c.in_scope AND m.content_state = 'stored' AND m.deleted_at IS NULL;

CREATE VIEW v_reactions AS
SELECT r.message_id, r.user_id, r.emoji, r.reacted_at, r.source
FROM reactions r
JOIN v_messages m ON m.id = r.message_id
JOIN v_members u ON u.id = r.user_id
WHERE r.removed_at IS NULL;
```

- [ ] **Step 4: Implement `panoptibot/db/roles.py`**

```python
from __future__ import annotations

import psycopg
from psycopg import sql

ML_ROLE = "panoptibot_ml"
ML_READABLE = ("v_messages", "v_reactions", "v_members", "heartbeat")


async def ensure_ml_role(conn: psycopg.AsyncConnection, password: str) -> None:
    """Create or refresh the read-only role the GPU host uses. Views run with owner rights,
    so SELECT on the views does not expose the underlying tables."""
    role = sql.Identifier(ML_ROLE)
    exists = await (
        await conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ML_ROLE,))
    ).fetchone()
    if exists is None:
        await conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(role))
    await conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(role, sql.Literal(password)))
    await conn.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(conn.info.dbname), role)
    )
    await conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    await conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(role))
    await conn.execute(
        sql.SQL("GRANT SELECT ON {} TO {}").format(
            sql.SQL(", ").join(sql.Identifier(name) for name in ML_READABLE), role
        )
    )
```

- [ ] **Step 5: Write `scripts/init_db.py` and register it**

```python
import asyncio
import os

import psycopg

from panoptibot.bot.config import load_settings
from panoptibot.db.migrate import apply_migrations
from panoptibot.db.roles import ensure_ml_role


async def _run() -> None:
    settings = load_settings(require_discord=False)
    async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        print(f"applied_migrations={await apply_migrations(conn)}")
        password = os.getenv("ML_DB_PASSWORD")
        if password:
            await ensure_ml_role(conn, password)
            print("ml_role=ok")
        else:
            print("ml_role=skipped (ML_DB_PASSWORD not set)")


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
```

Add to `[project.scripts]` in `pyproject.toml`:

```toml
panoptibot-init-db = "scripts.init_db:main"
```

- [ ] **Step 6: Run the tests and the script**

Run: `uv run python -m unittest tests/test_db_views.py -v`
Expected: 2 PASS.

Run: `uv run panoptibot-init-db`
Expected: `applied_migrations=['001_core.sql', '002_views.sql']` and `ml_role=skipped (ML_DB_PASSWORD not set)`. Run it again and it prints `applied_migrations=[]`.

- [ ] **Step 7: Commit**

```bash
git add panoptibot/db scripts/init_db.py pyproject.toml tests/test_db_views.py
git commit -m "feat: filtered v_* views, read-only ML role, init-db

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Scope policy and the content gate

**Files:**
- Create: `scope.toml`, `panoptibot/scope/__init__.py` (empty), `panoptibot/scope/policy.py`, `panoptibot/scope/gate.py`, `tests/test_scope.py`

**Interfaces:**
- Consumes: `fresh_database`, `requires_db` (T2)
- Produces:
  - `Scope` (frozen dataclass) with fields `version, approved, guild_id, announce_channel_id, notice_days, include: frozenset[int], exclude_categories: frozenset[int], locations: tuple[str, ...], external_apis, publish_model_weights`
  - `load_scope(path: Path) -> Scope`, which raises `ScopeError`
  - `channel_in_scope(scope, *, channel_id: int, parent_id: int | None, category_id: int | None) -> bool`
  - `content_state_for(*, gate_open: bool, author_is_bot: bool, author_opted_out: bool) -> str`
  - `render_policy(scope) -> str`
  - `GateAction` (StrEnum): `WAIT_APPROVAL, POST_NOTICE, WAIT_NOTICE, ENABLE, OPEN`
  - `next_gate_action(*, now, approved, notice_days, notice_posted_at, content_enabled_at) -> GateAction`
  - `GateRow(notice_posted_at, content_enabled_at)`
  - `async load_gate(conn, version) -> GateRow`
  - `async advance_gate(conn, scope, *, now, post_notice: Callable[[str], Awaitable[None]]) -> bool` (True when the gate is open)

- [ ] **Step 1: Write `scope.toml`**

```toml
# Panoptibot data scope: the policy members read via /privacy, and the config the bot enforces.
# Any change requires bumping `version`; the notice period then runs again for the new version.
# Revoking consent = set approved = false (content collection pauses immediately).
version = 1
approved = false                      # both admins agree, then set true (gate step 1)
guild_id = 0                          # set at deploy: the one server
announce_channel_id = 0               # set at deploy: where the policy notice is posted
notice_days = 7

[channels]
include = []                          # explicit allowlist of text/forum channel IDs; threads inherit
exclude_categories = []               # category IDs that are never collected

[processing]
locations = ["bot-host", "gpu-host"] # our machines, Tailscale-only
external_apis = false                 # must stay false
publish_model_weights = false         # must stay false
```

- [ ] **Step 2: Write the failing tests `tests/test_scope.py`**

```python
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.scope.gate import GateAction, advance_gate, load_gate, next_gate_action
from panoptibot.scope.policy import (
    ScopeError,
    channel_in_scope,
    content_state_for,
    load_scope,
    render_policy,
)

VALID = """
version = 3
approved = true
guild_id = 1
announce_channel_id = 2
notice_days = 7
[channels]
include = [100, 200]
exclude_categories = [900]
[processing]
locations = ["bot-host", "gpu-host"]
external_apis = false
publish_model_weights = false
"""

NOW = datetime(2026, 12, 9, tzinfo=UTC)


def write(text: str) -> Path:
    path = Path(mkdtemp()) / "scope.toml"
    path.write_text(text, encoding="utf-8")
    return path


class PolicyTest(unittest.TestCase):
    def test_load_valid(self) -> None:
        loaded = load_scope(write(VALID))
        self.assertEqual(loaded.version, 3)
        self.assertEqual(loaded.include, frozenset({100, 200}))
        self.assertEqual(loaded.exclude_categories, frozenset({900}))

    def test_rejects_external_apis(self) -> None:
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("external_apis = false", "external_apis = true")))

    def test_rejects_unset_ids(self) -> None:
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("guild_id = 1", "guild_id = 0")))

    def test_approved_requires_channels(self) -> None:
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("include = [100, 200]", "include = []")))

    def test_channel_in_scope(self) -> None:
        s = load_scope(write(VALID))
        self.assertTrue(channel_in_scope(s, channel_id=100, parent_id=None, category_id=1))
        self.assertTrue(channel_in_scope(s, channel_id=555, parent_id=100, category_id=1))  # thread
        self.assertFalse(channel_in_scope(s, channel_id=300, parent_id=None, category_id=1))
        self.assertFalse(channel_in_scope(s, channel_id=100, parent_id=None, category_id=900))

    def test_content_state_for(self) -> None:
        self.assertEqual(content_state_for(gate_open=True, author_is_bot=False, author_opted_out=False), "stored")
        self.assertEqual(content_state_for(gate_open=False, author_is_bot=False, author_opted_out=False), "pending")
        self.assertEqual(content_state_for(gate_open=True, author_is_bot=True, author_opted_out=False), "withheld")
        self.assertEqual(content_state_for(gate_open=True, author_is_bot=False, author_opted_out=True), "withheld")

    def test_render_policy_fits_one_discord_message(self) -> None:
        text = render_policy(load_scope(write(VALID)))
        self.assertIn("v3", text)
        self.assertIn("<#100>", text)
        self.assertLess(len(text), 2000)


class GateActionTest(unittest.TestCase):
    def action(self, **kwargs: object) -> GateAction:
        values = dict(now=NOW, approved=True, notice_days=7, notice_posted_at=None, content_enabled_at=None)
        values.update(kwargs)
        return next_gate_action(**values)

    def test_sequence(self) -> None:
        self.assertIs(self.action(approved=False), GateAction.WAIT_APPROVAL)
        self.assertIs(self.action(), GateAction.POST_NOTICE)
        self.assertIs(self.action(notice_posted_at=NOW - timedelta(days=6)), GateAction.WAIT_NOTICE)
        self.assertIs(self.action(notice_posted_at=NOW - timedelta(days=7)), GateAction.ENABLE)
        self.assertIs(self.action(notice_posted_at=NOW - timedelta(days=9), content_enabled_at=NOW), GateAction.OPEN)

    def test_unapproving_closes_an_open_gate(self) -> None:
        self.assertIs(
            self.action(approved=False, notice_posted_at=NOW, content_enabled_at=NOW),
            GateAction.WAIT_APPROVAL,
        )


@requires_db
class AdvanceGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_full_gate_walk(self) -> None:
        posted: list[str] = []

        async def post(text: str) -> None:
            posted.append(text)

        s = load_scope(write(VALID))
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                self.assertFalse(await advance_gate(conn, s, now=NOW, post_notice=post))
                self.assertEqual(len(posted), 1)
                self.assertFalse(await advance_gate(conn, s, now=NOW + timedelta(days=1), post_notice=post))
                self.assertEqual(len(posted), 1)
                self.assertTrue(await advance_gate(conn, s, now=NOW + timedelta(days=7), post_notice=post))
                self.assertTrue(await advance_gate(conn, s, now=NOW + timedelta(days=8), post_notice=post))
                gate = await load_gate(conn, s.version)
        self.assertEqual(gate.content_enabled_at, NOW + timedelta(days=7))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_scope.py -v`
Expected: ERROR, `No module named 'panoptibot.scope'`.

- [ ] **Step 4: Implement `panoptibot/scope/policy.py`**

```python
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib


class ScopeError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Scope:
    version: int
    approved: bool
    guild_id: int
    announce_channel_id: int
    notice_days: int
    include: frozenset[int]
    exclude_categories: frozenset[int]
    locations: tuple[str, ...]
    external_apis: bool
    publish_model_weights: bool


def load_scope(path: Path) -> Scope:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    channels = data.get("channels", {})
    processing = data.get("processing", {})
    scope = Scope(
        version=int(data["version"]),
        approved=bool(data.get("approved", False)),
        guild_id=int(data.get("guild_id", 0)),
        announce_channel_id=int(data.get("announce_channel_id", 0)),
        notice_days=int(data.get("notice_days", 7)),
        include=frozenset(int(x) for x in channels.get("include", [])),
        exclude_categories=frozenset(int(x) for x in channels.get("exclude_categories", [])),
        locations=tuple(str(x) for x in processing.get("locations", [])),
        external_apis=bool(processing.get("external_apis", False)),
        publish_model_weights=bool(processing.get("publish_model_weights", False)),
    )
    if scope.external_apis or scope.publish_model_weights:
        raise ScopeError("external_apis and publish_model_weights must stay false (spec 1 §7.2)")
    if scope.guild_id == 0 or scope.announce_channel_id == 0:
        raise ScopeError("set guild_id and announce_channel_id in scope.toml")
    if scope.approved and not scope.include:
        raise ScopeError("an approved scope must include at least one channel")
    return scope


def channel_in_scope(
    scope: Scope, *, channel_id: int, parent_id: int | None, category_id: int | None
) -> bool:
    if category_id is not None and category_id in scope.exclude_categories:
        return False
    return channel_id in scope.include or (parent_id is not None and parent_id in scope.include)


def content_state_for(*, gate_open: bool, author_is_bot: bool, author_opted_out: bool) -> str:
    if author_is_bot or author_opted_out:
        return "withheld"
    return "stored" if gate_open else "pending"


def render_policy(scope: Scope) -> str:
    channels = ", ".join(f"<#{cid}>" for cid in sorted(scope.include)) or "none yet"
    return "\n".join(
        [
            f"**Panoptibot data scope — v{scope.version}**",
            "Panoptibot is this server's cultural observatory and memory. This is exactly what it does with messages.",
            "",
            "**Collected:** messages, edits, deletions, reactions, replies, mentions, attachment info "
            "(files are never downloaded), channel and member names.",
            f"**Only in:** {channels} (and their threads).",
            "**Never collected:** DMs, voice, online status, other channels, bots' message text, "
            "or the text of anyone who opts out.",
            f"**Processed on:** {', '.join(scope.locations)} — our own machines, over Tailscale. "
            "No outside AI services.",
            "**Models:** trained privately on in-scope messages; weights are never published. Deleted "
            "messages and opted-out members are dropped from the next retrain (already-trained weights "
            "aren't unlearned before then).",
            "**Deleting a message** removes it from Panoptibot immediately if the bot is online, "
            "otherwise within a week.",
            "**Opt out any time:** `/privacy optout` purges the text of everything you wrote and "
            "removes you from all per-person features. `/privacy optin` reverses it.",
            f"Text collection starts {scope.notice_days} days after this notice.",
        ]
    )
```

- [ ] **Step 5: Implement `panoptibot/scope/gate.py`**

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Awaitable, Callable

import psycopg

from panoptibot.scope.policy import Scope, render_policy


class GateAction(StrEnum):
    WAIT_APPROVAL = "wait_approval"
    POST_NOTICE = "post_notice"
    WAIT_NOTICE = "wait_notice"
    ENABLE = "enable"
    OPEN = "open"


@dataclass(frozen=True, slots=True)
class GateRow:
    notice_posted_at: datetime | None
    content_enabled_at: datetime | None


def next_gate_action(
    *,
    now: datetime,
    approved: bool,
    notice_days: int,
    notice_posted_at: datetime | None,
    content_enabled_at: datetime | None,
) -> GateAction:
    if not approved:
        return GateAction.WAIT_APPROVAL
    if content_enabled_at is not None:
        return GateAction.OPEN
    if notice_posted_at is None:
        return GateAction.POST_NOTICE
    if now >= notice_posted_at + timedelta(days=notice_days):
        return GateAction.ENABLE
    return GateAction.WAIT_NOTICE


async def load_gate(conn: psycopg.AsyncConnection, version: int) -> GateRow:
    row = await (
        await conn.execute(
            "SELECT notice_posted_at, content_enabled_at FROM scope_state WHERE version = %s",
            (version,),
        )
    ).fetchone()
    return GateRow(*row) if row else GateRow(None, None)


async def advance_gate(
    conn: psycopg.AsyncConnection,
    scope: Scope,
    *,
    now: datetime,
    post_notice: Callable[[str], Awaitable[None]],
) -> bool:
    """Move the gate one step for the current scope version. Returns True when content is allowed."""
    gate = await load_gate(conn, scope.version)
    action = next_gate_action(
        now=now,
        approved=scope.approved,
        notice_days=scope.notice_days,
        notice_posted_at=gate.notice_posted_at,
        content_enabled_at=gate.content_enabled_at,
    )
    if action is GateAction.POST_NOTICE:
        await post_notice(render_policy(scope))
        await conn.execute(
            "INSERT INTO scope_state (version, notice_posted_at) VALUES (%s, %s)"
            " ON CONFLICT (version) DO UPDATE SET notice_posted_at = EXCLUDED.notice_posted_at",
            (scope.version, now),
        )
        return False
    if action is GateAction.ENABLE:
        await conn.execute(
            "UPDATE scope_state SET content_enabled_at = %s WHERE version = %s", (now, scope.version)
        )
        return True
    return action is GateAction.OPEN
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run python -m unittest tests/test_scope.py -v`
Expected: 10 PASS with `TEST_DATABASE_URL` set (7 policy, 2 gate-action, 1 advance-gate).

- [ ] **Step 7: Commit**

```bash
git add scope.toml panoptibot/scope tests/test_scope.py
git commit -m "feat: scope.toml policy, channel scope, content gate state machine

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Ingest facts and the store (all ingest SQL)

**Files:**
- Create: `panoptibot/ingest/__init__.py` (empty), `panoptibot/ingest/facts.py`, `panoptibot/ingest/store.py`, `tests/factories.py`, `tests/test_store.py`

**Interfaces:**
- Consumes: `Scope`, `channel_in_scope`, `content_state_for` (T4)
- Produces (`panoptibot/ingest/facts.py`):
  - `ChannelFacts(id, name, kind, parent_id, category_id)`
  - `AuthorFacts(id, display_name, is_bot)`
  - `MessageFacts(id, channel_id, author: AuthorFacts, created_at, edited_at, reply_to_id, mention_ids: tuple[int, ...], attachment_meta: tuple[dict, ...], sticker_ids: tuple[int, ...], content: str, raw: dict)`
  - `FetchedReaction(emoji: str, count: int, fetch_users: Callable[[], Awaitable[list[AuthorFacts]]])`
  - `FetchedMessage(facts: MessageFacts, reactions: tuple[FetchedReaction, ...])`
  - `snowflake_at(dt) -> int`
- Produces (`panoptibot/ingest/store.py`, every function takes `conn: psycopg.AsyncConnection` first):
  - `upsert_channel(conn, ch, *, in_scope: bool)`
  - `upsert_member(conn, author, *, joined_at=None)`
  - `set_member_left(conn, user_id, left_at: datetime | None)`
  - `upsert_message(conn, m, *, gate_open: bool, source: str, verified_at=None)`
  - `mark_deleted(conn, message_id, *, at)`
  - `mark_unseen_deleted(conn, channel_id, seen_ids: list[int], *, before_id: int, at) -> int`
  - `add_reaction(conn, message_id, user, emoji, *, reacted_at, source)`
  - `remove_reaction(conn, message_id, user_id, emoji, *, at)`
  - `clear_reactions(conn, message_id, *, emoji: str | None, at)`
  - `sync_reaction_users(conn, message_id, emoji, users: list[AuthorFacts], *, at)`
  - `active_reaction_counts(conn, message_id) -> dict[str, int]`
  - `set_opt_out(conn, user, opted_out: bool, *, at) -> int` (number of messages purged)
  - `apply_channel_scope(conn, scope) -> int` (number of messages purged)
  - `Cursor` (mutable dataclass), `load_cursor(conn, channel_id) -> Cursor`, `save_cursor(conn, cursor)`
- Produces (`tests/factories.py`): `make_scope(**overrides)`, `make_author(...)`, `make_message(...)`, `make_reaction(...)`, `make_fetched(...)`, `CHANNEL`

- [ ] **Step 1: Write `panoptibot/ingest/facts.py`**

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

DISCORD_EPOCH_MS = 1420070400000


def snowflake_at(dt: datetime) -> int:
    """Smallest Discord snowflake for a timestamp; ids below it were created before `dt`."""
    return (int(dt.timestamp() * 1000) - DISCORD_EPOCH_MS) << 22


@dataclass(frozen=True, slots=True)
class ChannelFacts:
    id: int
    name: str
    kind: str
    parent_id: int | None
    category_id: int | None


@dataclass(frozen=True, slots=True)
class AuthorFacts:
    id: int
    display_name: str
    is_bot: bool


@dataclass(frozen=True, slots=True)
class MessageFacts:
    id: int
    channel_id: int
    author: AuthorFacts
    created_at: datetime
    edited_at: datetime | None
    reply_to_id: int | None
    mention_ids: tuple[int, ...]
    attachment_meta: tuple[dict[str, Any], ...]
    sticker_ids: tuple[int, ...]
    content: str
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FetchedReaction:
    emoji: str
    count: int
    fetch_users: Callable[[], Awaitable[list[AuthorFacts]]]


@dataclass(frozen=True, slots=True)
class FetchedMessage:
    facts: MessageFacts
    reactions: tuple[FetchedReaction, ...]
```

- [ ] **Step 2: Write `tests/factories.py`**

```python
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from panoptibot.ingest.facts import (
    AuthorFacts,
    ChannelFacts,
    FetchedMessage,
    FetchedReaction,
    MessageFacts,
)
from panoptibot.scope.policy import Scope

BASE = datetime(2026, 1, 1, tzinfo=UTC)
CHANNEL = ChannelFacts(id=100, name="general", kind="TextChannel", parent_id=None, category_id=1)


def make_scope(**overrides: object) -> Scope:
    scope = Scope(
        version=1,
        approved=True,
        guild_id=1,
        announce_channel_id=2,
        notice_days=7,
        include=frozenset({100}),
        exclude_categories=frozenset({900}),
        locations=("bot-host", "gpu-host"),
        external_apis=False,
        publish_model_weights=False,
    )
    return replace(scope, **overrides)


def make_author(id: int = 10, name: str = "alice", bot: bool = False) -> AuthorFacts:
    return AuthorFacts(id=id, display_name=name, is_bot=bot)


def make_message(
    id: int,
    *,
    channel_id: int = 100,
    author: AuthorFacts | None = None,
    content: str = "hello",
    edited_at: datetime | None = None,
) -> MessageFacts:
    return MessageFacts(
        id=id,
        channel_id=channel_id,
        author=author or make_author(),
        created_at=BASE + timedelta(minutes=id),
        edited_at=edited_at,
        reply_to_id=None,
        mention_ids=(),
        attachment_meta=(),
        sticker_ids=(),
        content=content,
        raw={"type": 0, "embeds": []},
    )


def make_reaction(emoji: str, users: list[AuthorFacts]) -> FetchedReaction:
    async def fetch() -> list[AuthorFacts]:
        return list(users)

    return FetchedReaction(emoji=emoji, count=len(users), fetch_users=fetch)


def make_fetched(
    id: int,
    *,
    channel_id: int = 100,
    content: str = "hello",
    reactions: tuple[FetchedReaction, ...] = (),
) -> FetchedMessage:
    return FetchedMessage(
        facts=make_message(id, channel_id=channel_id, content=content), reactions=reactions
    )
```

- [ ] **Step 3: Write the failing tests `tests/test_store.py`**

```python
from datetime import UTC, datetime
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import CHANNEL, make_author, make_message, make_scope
from panoptibot.ingest.facts import ChannelFacts
from panoptibot.ingest import store

NOW = datetime(2026, 12, 9, tzinfo=UTC)


async def one(conn: psycopg.AsyncConnection, query: str, *params: object) -> tuple:
    return await (await conn.execute(query, params)).fetchone()


@requires_db
class StoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._db = fresh_database()
        url = await self._db.__aenter__()
        self.conn = await psycopg.AsyncConnection.connect(url, autocommit=True)
        await store.upsert_channel(self.conn, CHANNEL, in_scope=True)

    async def asyncTearDown(self) -> None:
        await self.conn.close()
        await self._db.__aexit__(None, None, None)

    async def test_upsert_is_idempotent_and_edits_overwrite(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="backfill")
        edited = make_message(1, content="edited", edited_at=NOW)
        await store.upsert_message(self.conn, edited, gate_open=True, source="backfill")
        row = await one(self.conn, "SELECT count(*), max(content), max(source) FROM messages")
        self.assertEqual(row, (1, "edited", "live"))

    async def test_gate_closed_stores_pending_without_content(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=False, source="live")
        row = await one(self.conn, "SELECT content_state, content, raw FROM messages WHERE id = 1")
        self.assertEqual(row, ("pending", None, None))

    async def test_closed_gate_does_not_downgrade_stored_content(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(1, content="x"), gate_open=False, source="backfill")
        row = await one(self.conn, "SELECT content_state, content FROM messages WHERE id = 1")
        self.assertEqual(row, ("stored", "hello"))

    async def test_bot_and_opted_out_authors_are_withheld(self) -> None:
        await store.upsert_message(self.conn, make_message(1, author=make_author(12, "botty", bot=True)), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(2), gate_open=True, source="live")
        purged = await store.set_opt_out(self.conn, make_author(), True, at=NOW)
        await store.upsert_message(self.conn, make_message(3), gate_open=True, source="live")
        rows = await (await self.conn.execute("SELECT id, content_state, content FROM messages ORDER BY id")).fetchall()
        self.assertEqual(purged, 1)
        self.assertEqual(rows, [(1, "withheld", None), (2, "withheld", None), (3, "withheld", None)])
        await store.set_opt_out(self.conn, make_author(), False, at=NOW)
        await store.upsert_message(self.conn, make_message(2), gate_open=True, source="backfill")
        self.assertEqual(await one(self.conn, "SELECT content FROM messages WHERE id = 2"), ("hello",))

    async def test_reactions_sync_add_remove_clear(self) -> None:
        a, b = make_author(10, "a"), make_author(11, "b")
        await store.sync_reaction_users(self.conn, 1, "A", [a, b], at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 2})
        await store.sync_reaction_users(self.conn, 1, "A", [a], at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 1})
        await store.add_reaction(self.conn, 1, b, "B", reacted_at=NOW, source="live")
        self.assertEqual(await one(self.conn, "SELECT reacted_at, source FROM reactions WHERE emoji = 'B'"), (NOW, "live"))
        await store.remove_reaction(self.conn, 1, b.id, "B", at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 1})
        await store.clear_reactions(self.conn, 1, emoji=None, at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {})
        self.assertIsNone((await one(self.conn, "SELECT reacted_at FROM reactions WHERE user_id = 10"))[0])

    async def test_deletions_purge_content(self) -> None:
        for mid in (1, 2, 3):
            await store.upsert_message(self.conn, make_message(mid), gate_open=True, source="live")
        await store.mark_deleted(self.conn, 1, at=NOW)
        marked = await store.mark_unseen_deleted(self.conn, 100, [3], before_id=3, at=NOW)
        rows = await (await self.conn.execute("SELECT id, content_state, content FROM messages ORDER BY id")).fetchall()
        self.assertEqual(marked, 1)
        self.assertEqual(rows, [(1, "deleted", None), (2, "deleted", None), (3, "stored", "hello")])

    async def test_apply_channel_scope_purges_by_config_not_availability(self) -> None:
        excluded = ChannelFacts(id=300, name="vent", kind="TextChannel", parent_id=None, category_id=900)
        thread = ChannelFacts(id=101, name="t", kind="Thread", parent_id=100, category_id=1)
        await store.upsert_channel(self.conn, excluded, in_scope=True)
        await store.upsert_channel(self.conn, thread, in_scope=True)
        await store.upsert_message(self.conn, make_message(1, channel_id=300), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(2, channel_id=101), gate_open=True, source="live")
        purged = await store.apply_channel_scope(self.conn, make_scope())
        rows = await (await self.conn.execute("SELECT id, in_scope FROM channels ORDER BY id")).fetchall()
        self.assertEqual(purged, 1)
        self.assertEqual(rows, [(100, True), (101, True), (300, False)])
        self.assertEqual(await one(self.conn, "SELECT array_agg(id) FROM messages"), ([2],))

    async def test_member_left_is_not_cleared_by_later_upserts(self) -> None:
        await store.upsert_member(self.conn, make_author())
        await store.set_member_left(self.conn, 10, NOW)
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="backfill")
        self.assertEqual(await one(self.conn, "SELECT left_at FROM members WHERE id = 10"), (NOW,))

    async def test_cursor_roundtrip(self) -> None:
        cursor = await store.load_cursor(self.conn, 100)
        self.assertEqual((cursor.newest_seen_id, cursor.backfill_complete), (None, False))
        cursor.newest_seen_id, cursor.oldest_seen_id, cursor.backfill_complete = 9, 1, True
        await store.save_cursor(self.conn, cursor)
        again = await store.load_cursor(self.conn, 100)
        self.assertEqual((again.newest_seen_id, again.oldest_seen_id, again.backfill_complete), (9, 1, True))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 4: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_store.py -v`
Expected: ERROR, `cannot import name 'store'`.

- [ ] **Step 5: Implement `panoptibot/ingest/store.py`**

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.types.json import Jsonb

from panoptibot.ingest.facts import AuthorFacts, ChannelFacts, MessageFacts
from panoptibot.scope.policy import Scope, channel_in_scope, content_state_for

PURGE = "content = NULL, raw = NULL"


async def upsert_channel(conn: psycopg.AsyncConnection, ch: ChannelFacts, *, in_scope: bool) -> None:
    await conn.execute(
        """INSERT INTO channels (id, name, kind, parent_id, category_id, in_scope, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, now())
           ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, kind = EXCLUDED.kind,
             parent_id = EXCLUDED.parent_id, category_id = EXCLUDED.category_id,
             in_scope = EXCLUDED.in_scope, updated_at = now()""",
        (ch.id, ch.name, ch.kind, ch.parent_id, ch.category_id, in_scope),
    )


async def upsert_member(
    conn: psycopg.AsyncConnection, author: AuthorFacts, *, joined_at: datetime | None = None
) -> None:
    await conn.execute(
        """INSERT INTO members (id, display_name, is_bot, joined_at, updated_at)
           VALUES (%s, %s, %s, %s, now())
           ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name,
             is_bot = EXCLUDED.is_bot, joined_at = COALESCE(EXCLUDED.joined_at, members.joined_at),
             updated_at = now()""",
        (author.id, author.display_name, author.is_bot, joined_at),
    )


async def set_member_left(conn: psycopg.AsyncConnection, user_id: int, left_at: datetime | None) -> None:
    await conn.execute("UPDATE members SET left_at = %s WHERE id = %s", (left_at, user_id))


async def _opted_out(conn: psycopg.AsyncConnection, user_id: int) -> bool:
    row = await (
        await conn.execute("SELECT opted_out_at IS NOT NULL FROM members WHERE id = %s", (user_id,))
    ).fetchone()
    return bool(row and row[0])


async def upsert_message(
    conn: psycopg.AsyncConnection,
    m: MessageFacts,
    *,
    gate_open: bool,
    source: str,
    verified_at: datetime | None = None,
) -> None:
    await upsert_member(conn, m.author)
    state = content_state_for(
        gate_open=gate_open,
        author_is_bot=m.author.is_bot,
        author_opted_out=await _opted_out(conn, m.author.id),
    )
    keep = state == "stored"
    # A closed gate (e.g. during a scope re-notice) never downgrades already-stored content;
    # 'withheld' (opt-out, bot) always wins.
    await conn.execute(
        """INSERT INTO messages (id, channel_id, author_id, created_at, edited_at, reply_to_id,
             mention_ids, attachment_meta, sticker_ids, content, content_state, raw, source, verified_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s::bigint[], %s, %s::bigint[], %s, %s, %s, %s, %s)
           ON CONFLICT (id) DO UPDATE SET
             edited_at = EXCLUDED.edited_at,
             mention_ids = EXCLUDED.mention_ids,
             attachment_meta = EXCLUDED.attachment_meta,
             sticker_ids = EXCLUDED.sticker_ids,
             content = CASE WHEN EXCLUDED.content_state = 'pending' AND messages.content_state = 'stored'
                            THEN messages.content ELSE EXCLUDED.content END,
             raw = CASE WHEN EXCLUDED.content_state = 'pending' AND messages.content_state = 'stored'
                        THEN messages.raw ELSE EXCLUDED.raw END,
             content_state = CASE WHEN EXCLUDED.content_state = 'pending' AND messages.content_state = 'stored'
                                  THEN 'stored' ELSE EXCLUDED.content_state END,
             deleted_at = NULL,
             verified_at = COALESCE(EXCLUDED.verified_at, messages.verified_at)""",
        (
            m.id, m.channel_id, m.author.id, m.created_at, m.edited_at, m.reply_to_id,
            list(m.mention_ids), Jsonb(list(m.attachment_meta)), list(m.sticker_ids),
            m.content if keep else None, state, Jsonb(m.raw) if keep else None, source, verified_at,
        ),
    )


async def mark_deleted(conn: psycopg.AsyncConnection, message_id: int, *, at: datetime) -> None:
    await conn.execute(
        f"UPDATE messages SET deleted_at = %s, content_state = 'deleted', {PURGE}"
        " WHERE id = %s AND deleted_at IS NULL",
        (at, message_id),
    )


async def mark_unseen_deleted(
    conn: psycopg.AsyncConnection, channel_id: int, seen_ids: list[int], *, before_id: int, at: datetime
) -> int:
    cur = await conn.execute(
        f"UPDATE messages SET deleted_at = %s, content_state = 'deleted', {PURGE}"
        " WHERE channel_id = %s AND id < %s AND deleted_at IS NULL AND id <> ALL(%s::bigint[])",
        (at, channel_id, before_id, seen_ids),
    )
    return cur.rowcount


async def add_reaction(
    conn: psycopg.AsyncConnection,
    message_id: int,
    user: AuthorFacts,
    emoji: str,
    *,
    reacted_at: datetime | None,
    source: str,
) -> None:
    await upsert_member(conn, user)
    await conn.execute(
        """INSERT INTO reactions (message_id, user_id, emoji, reacted_at, source)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (message_id, user_id, emoji) DO UPDATE SET removed_at = NULL,
             reacted_at = COALESCE(reactions.reacted_at, EXCLUDED.reacted_at)""",
        (message_id, user.id, emoji, reacted_at, source),
    )


async def remove_reaction(
    conn: psycopg.AsyncConnection, message_id: int, user_id: int, emoji: str, *, at: datetime
) -> None:
    await conn.execute(
        "UPDATE reactions SET removed_at = %s"
        " WHERE message_id = %s AND user_id = %s AND emoji = %s AND removed_at IS NULL",
        (at, message_id, user_id, emoji),
    )


async def clear_reactions(
    conn: psycopg.AsyncConnection, message_id: int, *, emoji: str | None, at: datetime
) -> None:
    await conn.execute(
        "UPDATE reactions SET removed_at = %s WHERE message_id = %s AND removed_at IS NULL"
        " AND (%s::text IS NULL OR emoji = %s)",
        (at, message_id, emoji, emoji),
    )


async def sync_reaction_users(
    conn: psycopg.AsyncConnection, message_id: int, emoji: str, users: list[AuthorFacts], *, at: datetime
) -> None:
    for user in users:
        await add_reaction(conn, message_id, user, emoji, reacted_at=None, source="backfill")
    await conn.execute(
        "UPDATE reactions SET removed_at = %s WHERE message_id = %s AND emoji = %s"
        " AND removed_at IS NULL AND user_id <> ALL(%s::bigint[])",
        (at, message_id, emoji, [user.id for user in users]),
    )


async def active_reaction_counts(conn: psycopg.AsyncConnection, message_id: int) -> dict[str, int]:
    rows = await (
        await conn.execute(
            "SELECT emoji, count(*) FROM reactions WHERE message_id = %s AND removed_at IS NULL"
            " GROUP BY emoji",
            (message_id,),
        )
    ).fetchall()
    return {emoji: int(count) for emoji, count in rows}


async def set_opt_out(
    conn: psycopg.AsyncConnection, user: AuthorFacts, opted_out: bool, *, at: datetime
) -> int:
    await upsert_member(conn, user)
    await conn.execute(
        "UPDATE members SET opted_out_at = %s WHERE id = %s", (at if opted_out else None, user.id)
    )
    if not opted_out:
        return 0
    cur = await conn.execute(
        f"UPDATE messages SET content_state = 'withheld', {PURGE}"
        " WHERE author_id = %s AND content_state IN ('stored', 'pending')",
        (user.id,),
    )
    return cur.rowcount


async def apply_channel_scope(conn: psycopg.AsyncConnection, scope: Scope) -> int:
    """Recompute in_scope from scope.toml + stored channel metadata, and purge anything that
    left scope. Never depends on whether Discord currently returns a channel."""
    rows = await (await conn.execute("SELECT id, parent_id, category_id FROM channels")).fetchall()
    out = [
        cid
        for cid, parent_id, category_id in rows
        if not channel_in_scope(scope, channel_id=cid, parent_id=parent_id, category_id=category_id)
    ]
    await conn.execute("UPDATE channels SET in_scope = (id <> ALL(%s::bigint[]))", (out,))
    await conn.execute(
        "DELETE FROM reactions WHERE message_id IN"
        " (SELECT id FROM messages WHERE channel_id = ANY(%s::bigint[]))",
        (out,),
    )
    cur = await conn.execute("DELETE FROM messages WHERE channel_id = ANY(%s::bigint[])", (out,))
    await conn.execute("DELETE FROM ingest_cursors WHERE channel_id = ANY(%s::bigint[])", (out,))
    return cur.rowcount


@dataclass(slots=True)
class Cursor:
    channel_id: int
    newest_seen_id: int | None = None
    oldest_seen_id: int | None = None
    backfill_complete: bool = False
    last_reconciled_at: datetime | None = None
    last_verified_at: datetime | None = None


async def load_cursor(conn: psycopg.AsyncConnection, channel_id: int) -> Cursor:
    row = await (
        await conn.execute(
            "SELECT newest_seen_id, oldest_seen_id, backfill_complete, last_reconciled_at,"
            " last_verified_at FROM ingest_cursors WHERE channel_id = %s",
            (channel_id,),
        )
    ).fetchone()
    return Cursor(channel_id, *row) if row else Cursor(channel_id)


async def save_cursor(conn: psycopg.AsyncConnection, c: Cursor) -> None:
    await conn.execute(
        """INSERT INTO ingest_cursors (channel_id, newest_seen_id, oldest_seen_id, backfill_complete,
             last_reconciled_at, last_verified_at) VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (channel_id) DO UPDATE SET newest_seen_id = EXCLUDED.newest_seen_id,
             oldest_seen_id = EXCLUDED.oldest_seen_id, backfill_complete = EXCLUDED.backfill_complete,
             last_reconciled_at = EXCLUDED.last_reconciled_at, last_verified_at = EXCLUDED.last_verified_at""",
        (c.channel_id, c.newest_seen_id, c.oldest_seen_id, c.backfill_complete,
         c.last_reconciled_at, c.last_verified_at),
    )
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run python -m unittest tests/test_store.py -v`
Expected: 9 PASS.

- [ ] **Step 7: Commit**

```bash
git add panoptibot/ingest tests/factories.py tests/test_store.py
git commit -m "feat: ingest facts and idempotent store with purge semantics

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Reconciler (backfill, catch-up, verify, content fill)

**Files:**
- Create: `panoptibot/ingest/reconciler.py`, `tests/test_reconciler.py`

**Interfaces:**
- Consumes: `Database` (T2), `store.*` and `Cursor` (T5), `facts.*` (T5), `Scope` and `channel_in_scope` (T4)
- Produces:
  - `HistorySource` (Protocol):
    - `async channels() -> list[ChannelFacts]`
    - `history(channel_id, *, before: int | None = None, after: int | None = None) -> AsyncIterator[FetchedMessage]`. With `after`, oldest-first newer than `after`. With `before`, newest-first older than `before`. With neither, newest-first over everything.
  - `RunSummary(channels: int, ingested: int, deleted: int)`
  - `Reconciler(db, source, scope, *, gate_open: Callable[[], bool], beat: Callable[[dict], Awaitable[None]], clock=..., page_size=100, verify_every=timedelta(days=7))`
  - `async Reconciler.run_once(*, force_verify: bool = False) -> RunSummary`

- [ ] **Step 1: Write the failing tests `tests/test_reconciler.py`**

```python
from __future__ import annotations

from datetime import UTC, datetime
from typing import AsyncIterator
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import CHANNEL, make_author, make_fetched, make_reaction, make_scope
from panoptibot.db.database import Database
from panoptibot.ingest.facts import ChannelFacts, FetchedMessage
from panoptibot.ingest.reconciler import Reconciler

OUT = ChannelFacts(id=300, name="vent", kind="TextChannel", parent_id=None, category_id=900)


class FakeSource:
    def __init__(self, messages: dict[int, list[FetchedMessage]]) -> None:
        self.messages = messages
        self.fail_after: int | None = None
        self.yielded = 0

    async def channels(self) -> list[ChannelFacts]:
        return [CHANNEL, OUT]

    async def history(
        self, channel_id: int, *, before: int | None = None, after: int | None = None
    ) -> AsyncIterator[FetchedMessage]:
        ordered = sorted(self.messages.get(channel_id, []), key=lambda f: f.facts.id)
        if after is not None:
            seq = [m for m in ordered if m.facts.id > after]
        elif before is not None:
            seq = [m for m in reversed(ordered) if m.facts.id < before]
        else:
            seq = list(reversed(ordered))
        for fetched in seq:
            if self.fail_after is not None and self.yielded >= self.fail_after:
                raise RuntimeError("discord went away")
            self.yielded += 1
            yield fetched


async def rows(url: str, query: str) -> list[tuple]:
    async with await psycopg.AsyncConnection.connect(url) as conn:
        return await (await conn.execute(query)).fetchall()


@requires_db
class ReconcilerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._db = fresh_database()
        self.url = await self._db.__aenter__()
        self.gate = True
        self.beats: list[dict] = []
        self.source = FakeSource({100: [make_fetched(i) for i in range(1, 251)], 300: [make_fetched(999, channel_id=300)]})

    async def asyncTearDown(self) -> None:
        await self._db.__aexit__(None, None, None)

    def reconciler(self) -> Reconciler:
        async def beat(details: dict) -> None:
            self.beats.append(details)

        return Reconciler(Database(self.url), self.source, make_scope(), gate_open=lambda: self.gate,
                          beat=beat, clock=lambda: datetime(2026, 12, 9, tzinfo=UTC))

    async def test_backfill_ingests_in_scope_only(self) -> None:
        summary = await self.reconciler().run_once()
        self.assertEqual((summary.channels, summary.ingested), (1, 250))
        self.assertEqual(await rows(self.url, "SELECT count(*) FROM messages"), [(250,)])
        self.assertEqual(await rows(self.url, "SELECT backfill_complete FROM ingest_cursors"), [(True,)])
        self.assertTrue(self.beats)

    async def test_interrupted_backfill_resumes_without_duplicates(self) -> None:
        self.source.fail_after = 150
        with self.assertRaises(RuntimeError):
            await self.reconciler().run_once()
        self.assertEqual(await rows(self.url, "SELECT count(*) FROM messages"), [(100,)])
        self.source.fail_after = None
        await self.reconciler().run_once()
        self.assertEqual(await rows(self.url, "SELECT count(*), min(id), max(id) FROM messages"), [(250, 1, 250)])

    async def test_catch_up_ingests_new_messages(self) -> None:
        await self.reconciler().run_once()
        self.source.messages[100].append(make_fetched(251))
        summary = await self.reconciler().run_once()
        self.assertEqual(summary.ingested, 1)
        self.assertEqual(await rows(self.url, "SELECT max(id) FROM messages"), [(251,)])

    async def test_verify_marks_deleted_and_fills_content(self) -> None:
        self.gate = False
        await self.reconciler().run_once()
        self.assertEqual(await rows(self.url, "SELECT DISTINCT content_state FROM messages"), [("pending",)])
        self.gate = True
        self.source.messages[100] = [m for m in self.source.messages[100] if m.facts.id != 7]
        summary = await self.reconciler().run_once(force_verify=True)
        self.assertEqual(summary.deleted, 1)
        states = dict(await rows(self.url, "SELECT content_state, count(*) FROM messages GROUP BY 1"))
        self.assertEqual(states, {"stored": 249, "deleted": 1})

    async def test_reaction_mismatch_resyncs_users(self) -> None:
        a, b = make_author(10, "a"), make_author(11, "b")
        self.source.messages[100] = [make_fetched(1, reactions=(make_reaction("A", [a, b]),))]
        await self.reconciler().run_once()
        self.source.messages[100] = [make_fetched(1, reactions=(make_reaction("A", [a]),))]
        await self.reconciler().run_once(force_verify=True)
        self.assertEqual(
            await rows(self.url, "SELECT user_id FROM reactions WHERE removed_at IS NULL"), [(10,)]
        )


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_reconciler.py -v`
Expected: ERROR, `No module named 'panoptibot.ingest.reconciler'`.

- [ ] **Step 3: Implement `panoptibot/ingest/reconciler.py`**

```python
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol

import psycopg

from panoptibot.db.database import Database
from panoptibot.ingest import store
from panoptibot.ingest.facts import ChannelFacts, FetchedMessage, snowflake_at
from panoptibot.scope.policy import Scope, channel_in_scope


class HistorySource(Protocol):
    async def channels(self) -> list[ChannelFacts]: ...

    def history(
        self, channel_id: int, *, before: int | None = None, after: int | None = None
    ) -> AsyncIterator[FetchedMessage]: ...


@dataclass(slots=True)
class RunSummary:
    channels: int = 0
    ingested: int = 0
    deleted: int = 0


class Reconciler:
    """Discord's history is the durable queue: backfill, catch up, and verify against it."""

    def __init__(
        self,
        db: Database,
        source: HistorySource,
        scope: Scope,
        *,
        gate_open: Callable[[], bool],
        beat: Callable[[dict[str, Any]], Awaitable[None]],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        page_size: int = 100,
        verify_every: timedelta = timedelta(days=7),
    ) -> None:
        self.db = db
        self.source = source
        self.scope = scope
        self.gate_open = gate_open
        self.beat = beat
        self.clock = clock
        self.page_size = page_size
        self.verify_every = verify_every

    def _in_scope(self, ch: ChannelFacts) -> bool:
        return channel_in_scope(
            self.scope, channel_id=ch.id, parent_id=ch.parent_id, category_id=ch.category_id
        )

    async def run_once(self, *, force_verify: bool = False) -> RunSummary:
        channels = await self.source.channels()
        async with self.db.connection() as conn:
            for ch in channels:
                await store.upsert_channel(conn, ch, in_scope=self._in_scope(ch))
            await store.apply_channel_scope(conn, self.scope)
        summary = RunSummary()
        for ch in channels:
            if self._in_scope(ch):
                await self._sync_channel(ch.id, force_verify, summary)
                summary.channels += 1
        await self.beat({"phase": "done", **asdict(summary)})
        return summary

    async def _sync_channel(self, channel_id: int, force_verify: bool, summary: RunSummary) -> None:
        async with self.db.connection() as conn:
            cursor = await store.load_cursor(conn, channel_id)
        if cursor.newest_seen_id is not None:
            await self._consume(self.source.history(channel_id, after=cursor.newest_seen_id), cursor, summary)
        if not cursor.backfill_complete:
            await self._consume(self.source.history(channel_id, before=cursor.oldest_seen_id), cursor, summary)
            cursor.backfill_complete = True
            cursor.last_verified_at = self.clock()  # a full backfill is as good as a verify
        elif force_verify or (
            cursor.last_verified_at is None or self.clock() - cursor.last_verified_at >= self.verify_every
        ):
            await self._verify(channel_id, cursor, summary)
        cursor.last_reconciled_at = self.clock()
        async with self.db.connection() as conn:
            await store.save_cursor(conn, cursor)

    async def _consume(
        self,
        messages: AsyncIterator[FetchedMessage],
        cursor: store.Cursor,
        summary: RunSummary,
        *,
        verified_at: datetime | None = None,
        seen: list[int] | None = None,
    ) -> None:
        batch: list[FetchedMessage] = []
        async for fetched in messages:
            batch.append(fetched)
            if seen is not None:
                seen.append(fetched.facts.id)
            if len(batch) >= self.page_size:
                await self._write(batch, cursor, summary, verified_at)
                batch = []
        if batch:
            await self._write(batch, cursor, summary, verified_at)

    async def _write(
        self,
        batch: list[FetchedMessage],
        cursor: store.Cursor,
        summary: RunSummary,
        verified_at: datetime | None,
    ) -> None:
        async with self.db.connection() as conn:
            for fetched in batch:
                await store.upsert_message(
                    conn, fetched.facts, gate_open=self.gate_open(), source="backfill", verified_at=verified_at
                )
                await self._sync_reactions(conn, fetched)
            ids = [f.facts.id for f in batch]
            cursor.newest_seen_id = max(ids + [cursor.newest_seen_id or 0])
            cursor.oldest_seen_id = min(ids + ([cursor.oldest_seen_id] if cursor.oldest_seen_id else []))
            await store.save_cursor(conn, cursor)
        summary.ingested += len(batch)
        await self.beat({"phase": "page", "channel_id": cursor.channel_id, "ingested": summary.ingested})

    async def _sync_reactions(self, conn: psycopg.AsyncConnection, fetched: FetchedMessage) -> None:
        stored = await store.active_reaction_counts(conn, fetched.facts.id)
        for reaction in fetched.reactions:
            if stored.get(reaction.emoji) != reaction.count:
                users = await reaction.fetch_users()
                await store.sync_reaction_users(conn, fetched.facts.id, reaction.emoji, users, at=self.clock())
        for emoji in stored.keys() - {r.emoji for r in fetched.reactions}:
            await store.sync_reaction_users(conn, fetched.facts.id, emoji, [], at=self.clock())

    async def _verify(self, channel_id: int, cursor: store.Cursor, summary: RunSummary) -> None:
        started = self.clock()
        seen: list[int] = []
        # If iteration raises, we never reach the deletion step: a failed scan deletes nothing.
        await self._consume(self.source.history(channel_id), cursor, summary, verified_at=started, seen=seen)
        async with self.db.connection() as conn:
            summary.deleted += await store.mark_unseen_deleted(
                conn, channel_id, seen, before_id=snowflake_at(started), at=started
            )
        cursor.last_verified_at = started
```

Note on the verify path: `_consume` counts verified rows toward `summary.ingested`. That's acceptable, because it's a work counter, not a count of new rows.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run python -m unittest tests/test_reconciler.py -v`
Expected: 5 PASS.

- [ ] **Step 5: Commit**

```bash
git add panoptibot/ingest/reconciler.py tests/test_reconciler.py
git commit -m "feat: reconciler — resumable backfill, catch-up, verify, content fill

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: discord.py adapter, live event handlers, service wiring

**Files:**
- Create: `panoptibot/ingest/discord_adapter.py`, `panoptibot/ingest/live.py`, `tests/test_live.py`
- Rewrite: `panoptibot/bot/context.py`
- Modify: `panoptibot/bot/main.py` (construct the services and route events)

**Interfaces:**
- Consumes: `store.*` (T5), `facts.*` (T5), `Scope`, `channel_in_scope`, `load_scope` (T4), `Database` (T2)
- Produces:
  - `channel_facts(channel) -> ChannelFacts`, `author_facts(user) -> AuthorFacts`, `message_facts(message) -> MessageFacts`, `fetched_message(message) -> FetchedMessage`
  - `DiscordHistorySource(client, scope)`, which implements `HistorySource`
  - Live handlers `on_message(services, message)`, `on_message_edit(services, payload)`, `on_message_delete(services, payload)`, `on_bulk_delete(services, payload)`, `on_reaction_add(services, payload, channel)`, `on_reaction_remove(services, payload, channel)`, `on_reaction_clear(services, payload, channel, emoji)`, `on_member_join(services, member)`, `on_member_remove(services, payload)`, `on_member_update(services, member)`
  - `ServiceContainer` fields: `settings, logger, rate_limiter, db, scope, gate_open=False, force_verify=False, wake=asyncio.Event()`

- [ ] **Step 1: Write the failing tests `tests/test_live.py`**

```python
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import make_scope
from panoptibot.bot.config import Settings
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.db.database import Database
from panoptibot.ingest import live
from panoptibot.ingest.discord_adapter import channel_facts, message_facts

NOW = datetime(2026, 12, 9, tzinfo=UTC)


def services(db_url: str, logs: Path) -> ServiceContainer:
    settings = Settings(
        discord_token="", admin_channel_id=1, guild_id=1, database_url=db_url, qdrant_url="",
        qdrant_api_key="", scope_path=Path("scope.toml"), server_tz="Asia/Seoul", logs_dir=logs,
        log_retention_days=30, command_rate_limit_count=4, command_rate_limit_window=60,
    )
    return ServiceContainer(
        settings=settings, logger=JsonlLogger("test", logs), rate_limiter=SlidingWindowRateLimiter(4, 60),
        db=Database(db_url, connect_timeout=1), scope=make_scope(), gate_open=True,
    )


def message(id: int, channel_id: int = 100, category_id: int = 1) -> NS:
    channel = NS(id=channel_id, name="general", category_id=category_id)
    author = NS(id=10, display_name="alice", name="alice", bot=False)
    return NS(
        id=id, guild=NS(id=1), channel=channel, author=author, created_at=NOW, edited_at=None,
        reference=None, mentions=[], attachments=[], stickers=[], content="hi",
        type=NS(value=0), flags=NS(value=0), embeds=[], reactions=[],
    )


class AdapterTest(unittest.TestCase):
    def test_thread_inherits_parent_category(self) -> None:
        parent = NS(id=100, name="general", category_id=7)
        thread = NS(id=555, name="t", parent_id=100, parent=parent)
        facts = channel_facts(thread)
        self.assertEqual((facts.parent_id, facts.category_id), (100, 7))

    def test_message_facts(self) -> None:
        facts = message_facts(message(1))
        self.assertEqual((facts.id, facts.channel_id, facts.author.id, facts.content), (1, 100, 10, "hi"))
        self.assertEqual(facts.raw, {"type": 0, "flags": 0, "embeds": []})


class LiveDownTest(unittest.IsolatedAsyncioTestCase):
    async def test_database_down_logs_and_does_not_raise(self) -> None:
        with TemporaryDirectory() as logs:
            svc = services("postgresql://nobody:x@127.0.0.1:1/none", Path(logs))
            await live.on_message(svc, message(1))
            self.assertTrue(list((Path(logs) / "errors").glob("*.jsonl")))


@requires_db
class LiveTest(unittest.IsolatedAsyncioTestCase):
    async def test_in_scope_stored_out_of_scope_ignored(self) -> None:
        with TemporaryDirectory() as logs:
            async with fresh_database() as url:
                svc = services(url, Path(logs))
                await live.on_message(svc, message(1))
                await live.on_message(svc, message(2, channel_id=300))
                await live.on_message(svc, message(3, category_id=900))
                await live.on_message_delete(svc, NS(guild_id=1, message_id=1))
                async with await psycopg.AsyncConnection.connect(url) as conn:
                    rows = await (await conn.execute("SELECT id, content_state FROM messages")).fetchall()
                    channels = await (await conn.execute("SELECT id FROM channels")).fetchall()
        self.assertEqual(rows, [(1, "deleted")])
        self.assertEqual(channels, [(100,)])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_live.py -v`
Expected: ERROR, `No module named 'panoptibot.ingest.live'`, and `ServiceContainer` has no `db` field yet.

- [ ] **Step 3: Rewrite `panoptibot/bot/context.py`**

```python
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from panoptibot.bot.config import Settings
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.db.database import Database
from panoptibot.scope.policy import Scope


@dataclass(slots=True)
class ServiceContainer:
    settings: Settings
    logger: JsonlLogger
    rate_limiter: SlidingWindowRateLimiter
    db: Database
    scope: Scope
    gate_open: bool = False
    force_verify: bool = False
    wake: asyncio.Event = field(default_factory=asyncio.Event)
```

- [ ] **Step 4: Implement `panoptibot/ingest/discord_adapter.py`**

```python
from __future__ import annotations

from typing import Any, AsyncIterator

import discord

from panoptibot.ingest.facts import (
    AuthorFacts,
    ChannelFacts,
    FetchedMessage,
    FetchedReaction,
    MessageFacts,
)
from panoptibot.scope.policy import Scope


def channel_facts(channel: Any) -> ChannelFacts:
    parent = getattr(channel, "parent", None)  # threads only
    return ChannelFacts(
        id=channel.id,
        name=getattr(channel, "name", None) or str(channel.id),
        kind=type(channel).__name__,
        parent_id=getattr(channel, "parent_id", None),
        category_id=getattr(parent if parent is not None else channel, "category_id", None),
    )


def author_facts(user: Any) -> AuthorFacts:
    return AuthorFacts(
        id=user.id,
        display_name=getattr(user, "display_name", None) or user.name,
        is_bot=bool(user.bot),
    )


def message_facts(message: Any) -> MessageFacts:
    return MessageFacts(
        id=message.id,
        channel_id=message.channel.id,
        author=author_facts(message.author),
        created_at=message.created_at,
        edited_at=message.edited_at,
        reply_to_id=message.reference.message_id if message.reference else None,
        mention_ids=tuple(user.id for user in message.mentions),
        attachment_meta=tuple(
            {"filename": a.filename, "content_type": a.content_type, "size": a.size}
            for a in message.attachments
        ),
        sticker_ids=tuple(sticker.id for sticker in message.stickers),
        content=message.content or "",
        raw={
            "type": message.type.value,
            "flags": message.flags.value,
            "embeds": [embed.to_dict() for embed in message.embeds],
        },
    )


def _users_fetcher(reaction: Any):
    async def fetch() -> list[AuthorFacts]:
        return [author_facts(user) async for user in reaction.users(limit=None)]

    return fetch


def fetched_message(message: Any) -> FetchedMessage:
    return FetchedMessage(
        facts=message_facts(message),
        reactions=tuple(
            FetchedReaction(emoji=str(r.emoji), count=r.count, fetch_users=_users_fetcher(r))
            for r in message.reactions
        ),
    )


class DiscordHistorySource:
    def __init__(self, client: discord.Client, scope: Scope) -> None:
        self.client = client
        self.scope = scope

    async def channels(self) -> list[ChannelFacts]:
        guild = self.client.get_guild(self.scope.guild_id)
        if guild is None:
            return []
        found: list[ChannelFacts] = []
        for channel_id in sorted(self.scope.include):
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue
            if isinstance(channel, discord.abc.Messageable):
                found.append(channel_facts(channel))
            if isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
                threads = list(channel.threads)
                async for thread in channel.archived_threads(limit=None):
                    threads.append(thread)
                found.extend(channel_facts(thread) for thread in threads)
        return found

    async def history(
        self, channel_id: int, *, before: int | None = None, after: int | None = None
    ) -> AsyncIterator[FetchedMessage]:
        channel = self.client.get_channel(channel_id) or await self.client.fetch_channel(channel_id)
        kwargs: dict[str, Any] = {"limit": None}
        if after is not None:
            kwargs.update(after=discord.Object(id=after), oldest_first=True)
        elif before is not None:
            kwargs.update(before=discord.Object(id=before), oldest_first=False)
        async for message in channel.history(**kwargs):
            yield fetched_message(message)
```

- [ ] **Step 5: Implement `panoptibot/ingest/live.py`**

```python
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Awaitable, Callable
import traceback

import psycopg

from panoptibot.bot.context import ServiceContainer
from panoptibot.ingest import store
from panoptibot.ingest.discord_adapter import author_facts, channel_facts, message_facts
from panoptibot.scope.policy import channel_in_scope

Op = Callable[[psycopg.AsyncConnection], Awaitable[None]]


async def _guarded(services: ServiceContainer, event: str, ident: object, op: Op) -> None:
    """Write through to Postgres; on any failure log and move on. The reconciler repairs gaps."""
    try:
        async with services.db.connection() as conn:
            await op(conn)
    except Exception as exc:
        services.logger.error(
            event,
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "id": str(ident),
                "error": str(exc),
                "traceback": traceback.format_exc(),
            },
        )


def _in_scope(services: ServiceContainer, channel: Any) -> bool:
    if channel is None:
        return False
    facts = channel_facts(channel)
    return channel_in_scope(
        services.scope, channel_id=facts.id, parent_id=facts.parent_id, category_id=facts.category_id
    )


def _our_guild(services: ServiceContainer, guild_id: int | None) -> bool:
    return guild_id == services.scope.guild_id


async def on_message(services: ServiceContainer, message: Any) -> None:
    if message.guild is None or not _our_guild(services, message.guild.id) or not _in_scope(services, message.channel):
        return

    async def op(conn: psycopg.AsyncConnection) -> None:
        await store.upsert_channel(conn, channel_facts(message.channel), in_scope=True)
        await store.upsert_message(conn, message_facts(message), gate_open=services.gate_open, source="live")

    await _guarded(services, "live_message_failed", message.id, op)


async def on_message_edit(services: ServiceContainer, payload: Any) -> None:
    await on_message(services, payload.message)


async def on_message_delete(services: ServiceContainer, payload: Any) -> None:
    if not _our_guild(services, payload.guild_id):
        return
    now = datetime.now(UTC)
    await _guarded(services, "live_delete_failed", payload.message_id,
                   lambda conn: store.mark_deleted(conn, payload.message_id, at=now))


async def on_bulk_delete(services: ServiceContainer, payload: Any) -> None:
    if not _our_guild(services, payload.guild_id):
        return
    now = datetime.now(UTC)

    async def op(conn: psycopg.AsyncConnection) -> None:
        for message_id in payload.message_ids:
            await store.mark_deleted(conn, message_id, at=now)

    await _guarded(services, "live_bulk_delete_failed", len(payload.message_ids), op)


async def on_reaction_add(services: ServiceContainer, payload: Any, channel: Any) -> None:
    if not _our_guild(services, payload.guild_id) or not _in_scope(services, channel) or payload.member is None:
        return
    now = datetime.now(UTC)
    await _guarded(
        services, "live_reaction_add_failed", payload.message_id,
        lambda conn: store.add_reaction(conn, payload.message_id, author_facts(payload.member),
                                        str(payload.emoji), reacted_at=now, source="live"),
    )


async def on_reaction_remove(services: ServiceContainer, payload: Any, channel: Any) -> None:
    if not _our_guild(services, payload.guild_id) or not _in_scope(services, channel):
        return
    now = datetime.now(UTC)
    await _guarded(
        services, "live_reaction_remove_failed", payload.message_id,
        lambda conn: store.remove_reaction(conn, payload.message_id, payload.user_id, str(payload.emoji), at=now),
    )


async def on_reaction_clear(services: ServiceContainer, payload: Any, channel: Any, emoji: str | None) -> None:
    if not _our_guild(services, payload.guild_id) or not _in_scope(services, channel):
        return
    now = datetime.now(UTC)
    await _guarded(
        services, "live_reaction_clear_failed", payload.message_id,
        lambda conn: store.clear_reactions(conn, payload.message_id, emoji=emoji, at=now),
    )


async def on_member_join(services: ServiceContainer, member: Any) -> None:
    if not _our_guild(services, member.guild.id):
        return

    async def op(conn: psycopg.AsyncConnection) -> None:
        await store.upsert_member(conn, author_facts(member), joined_at=member.joined_at)
        await store.set_member_left(conn, member.id, None)

    await _guarded(services, "live_member_join_failed", member.id, op)


async def on_member_update(services: ServiceContainer, member: Any) -> None:
    if not _our_guild(services, member.guild.id):
        return
    await _guarded(services, "live_member_update_failed", member.id,
                   lambda conn: store.upsert_member(conn, author_facts(member), joined_at=member.joined_at))


async def on_member_remove(services: ServiceContainer, payload: Any) -> None:
    if not _our_guild(services, payload.guild_id):
        return
    now = datetime.now(UTC)
    await _guarded(services, "live_member_remove_failed", payload.user.id,
                   lambda conn: store.set_member_left(conn, payload.user.id, now))
```

- [ ] **Step 6: Wire the services and events in `panoptibot/bot/main.py`**

Replace the `__init__` body's `self.services = ...` block, and add the event methods. The full new `panoptibot/bot/main.py`:

```python
from __future__ import annotations

import discord
from discord import app_commands

from panoptibot.bot.config import load_settings
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.commands import help as help_command
from panoptibot.db.database import Database
from panoptibot.ingest import live
from panoptibot.scope.policy import load_scope


class PanoptibotClient(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        settings = load_settings()
        self.services = ServiceContainer(
            settings=settings,
            logger=JsonlLogger(service_name="panoptibot", base_dir=settings.logs_dir),
            rate_limiter=SlidingWindowRateLimiter(
                limit=settings.command_rate_limit_count,
                window_seconds=settings.command_rate_limit_window,
            ),
            db=Database(settings.database_url),
            scope=load_scope(settings.scope_path),
        )

    async def setup_hook(self) -> None:
        help_command.register(self.tree, self.services)
        await self._sync_commands()

    async def _sync_commands(self) -> None:
        guild_id = self.services.settings.guild_id
        if guild_id is None:
            await self.tree.sync()
            return
        guild = discord.Object(id=guild_id)
        existing = list(self.tree.get_commands())
        self.tree.clear_commands(guild=None)
        await self.tree.sync()
        for command in existing:
            self.tree.add_command(command)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    # --- live ingestion -------------------------------------------------
    async def on_message(self, message: discord.Message) -> None:
        await live.on_message(self.services, message)

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        await live.on_message_edit(self.services, payload)

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await live.on_message_delete(self.services, payload)

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        await live.on_bulk_delete(self.services, payload)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await live.on_reaction_add(self.services, payload, self.get_channel(payload.channel_id))

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await live.on_reaction_remove(self.services, payload, self.get_channel(payload.channel_id))

    async def on_raw_reaction_clear(self, payload: discord.RawReactionClearEvent) -> None:
        await live.on_reaction_clear(self.services, payload, self.get_channel(payload.channel_id), None)

    async def on_raw_reaction_clear_emoji(self, payload: discord.RawReactionClearEmojiEvent) -> None:
        await live.on_reaction_clear(
            self.services, payload, self.get_channel(payload.channel_id), str(payload.emoji)
        )

    async def on_member_join(self, member: discord.Member) -> None:
        await live.on_member_join(self.services, member)

    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        await live.on_member_update(self.services, after)

    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent) -> None:
        await live.on_member_remove(self.services, payload)


def run() -> None:
    client = PanoptibotClient()
    client.run(client.services.settings.discord_token, log_handler=None)


if __name__ == "__main__":
    run()
```

- [ ] **Step 7: Run the tests and the compile check**

Run: `uv run python -m unittest tests/test_live.py -v && uv run python -m compileall -q panoptibot`
Expected: 4 PASS (2 adapter, 1 down, 1 live), and compileall is silent.

- [ ] **Step 8: Commit**

```bash
git add panoptibot/ingest panoptibot/bot tests/test_live.py
git commit -m "feat: discord adapter, live ingestion handlers, service wiring

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Heartbeat, error counter, background runtime

**Files:**
- Create: `panoptibot/ops/__init__.py` (empty), `panoptibot/ops/heartbeat.py`, `panoptibot/bot/runtime.py`, `tests/test_heartbeat.py`
- Modify: `panoptibot/bot/logger.py` (error counter), `panoptibot/bot/main.py` (start and stop the runtime, sync members)

**Interfaces:**
- Consumes: `Database` (T2), `advance_gate` (T4), `store.upsert_member` (T5), `Reconciler` (T6), `DiscordHistorySource`, `author_facts` (T7), `ServiceContainer` (T7)
- Produces:
  - `async beat(conn, service: str, details: dict) -> None`
  - `async read_beats(conn) -> dict[str, tuple[datetime, dict]]`
  - `JsonlLogger.errors_last_hour() -> int`
  - `Runtime(client, services)` with `.start() -> list[asyncio.Task]` and `async .sync_members(guild)`
  - Heartbeat `details` keys for `bot`: `latency_ms`, `gate_open`, `errors_1h`

- [ ] **Step 1: Write the failing tests `tests/test_heartbeat.py`**

```python
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.bot.logger import JsonlLogger
from panoptibot.ops.heartbeat import beat, read_beats


class ErrorCounterTest(unittest.TestCase):
    def test_counts_errors(self) -> None:
        with TemporaryDirectory() as logs:
            logger = JsonlLogger("test", Path(logs))
            logger.error("a", {})
            logger.error("b", {})
            self.assertEqual(logger.errors_last_hour(), 2)


@requires_db
class HeartbeatTest(unittest.IsolatedAsyncioTestCase):
    async def test_beat_upserts(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await beat(conn, "bot", {"errors_1h": 1})
                await beat(conn, "bot", {"errors_1h": 2})
                beats = await read_beats(conn)
        self.assertEqual(list(beats), ["bot"])
        self.assertEqual(beats["bot"][1], {"errors_1h": 2})


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_heartbeat.py -v`
Expected: ERROR, `No module named 'panoptibot.ops'`.

- [ ] **Step 3: Implement `panoptibot/ops/heartbeat.py`**

```python
from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


async def beat(conn: psycopg.AsyncConnection, service: str, details: dict[str, Any]) -> None:
    await conn.execute(
        "INSERT INTO heartbeat (service, beat_at, details) VALUES (%s, now(), %s)"
        " ON CONFLICT (service) DO UPDATE SET beat_at = now(), details = EXCLUDED.details",
        (service, Jsonb(details)),
    )


async def read_beats(conn: psycopg.AsyncConnection) -> dict[str, tuple[datetime, dict[str, Any]]]:
    rows = await (await conn.execute("SELECT service, beat_at, details FROM heartbeat")).fetchall()
    return {service: (beat_at, details) for service, beat_at, details in rows}
```

- [ ] **Step 4: Add the error counter to `panoptibot/bot/logger.py`**

Replace the `JsonlLogger` class with:

```python
@dataclass(slots=True)
class JsonlLogger:
    service_name: str
    base_dir: Path
    _recent: deque[float] = field(default_factory=deque)

    def error(self, event_name: str, payload: dict[str, object]) -> None:
        self._recent.append(monotonic())
        record = {"service": self.service_name, "event": event_name, **payload}
        target = self.base_dir / "errors" / f"{datetime.now(UTC):%Y-%m-%d}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab") as handle:
            handle.write(json.dumps(record, default=str).encode("utf-8") + b"\n")

    def errors_last_hour(self) -> int:
        cutoff = monotonic() - 3600
        while self._recent and self._recent[0] < cutoff:
            self._recent.popleft()
        return len(self._recent)
```

Update the imports at the top of the file:

```python
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
import json
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run python -m unittest tests/test_heartbeat.py -v`
Expected: 2 PASS.

- [ ] **Step 6: Implement `panoptibot/bot/runtime.py`**

```python
from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any
import traceback

import discord

from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import cleanup_old_logs
from panoptibot.ingest import store
from panoptibot.ingest.discord_adapter import DiscordHistorySource, author_facts
from panoptibot.ingest.reconciler import Reconciler
from panoptibot.ops.heartbeat import beat
from panoptibot.scope.gate import advance_gate

HEARTBEAT_SECONDS = 60
RECONCILE_SECONDS = 30 * 60
MAINTENANCE_SECONDS = 24 * 60 * 60


class Runtime:
    """Background loops. Every loop survives any exception: log, wait, try again."""

    def __init__(self, client: discord.Client, services: ServiceContainer) -> None:
        self.client = client
        self.services = services
        self.reconciler = Reconciler(
            services.db,
            DiscordHistorySource(client, services.scope),
            services.scope,
            gate_open=lambda: services.gate_open,
            beat=self._beat_reconciler,
        )
        self._db_up = True

    def start(self) -> list[asyncio.Task[None]]:
        return [
            asyncio.create_task(self._heartbeat_loop()),
            asyncio.create_task(self._reconcile_loop()),
            asyncio.create_task(self._maintenance_loop()),
        ]

    def _log(self, event: str, exc: BaseException) -> None:
        self.services.logger.error(
            event,
            {"timestamp": datetime.now(UTC).isoformat(), "error": str(exc), "traceback": traceback.format_exc()},
        )

    async def _beat_reconciler(self, details: dict[str, Any]) -> None:
        try:
            async with self.services.db.connection() as conn:
                await beat(conn, "reconciler", details)
        except Exception as exc:
            self._log("reconciler_beat_failed", exc)

    async def _heartbeat_loop(self) -> None:
        while True:
            latency = await self.services.db.ping()
            if latency is None:
                self._db_up = False
            else:
                if not self._db_up:
                    self.services.wake.set()  # DB is back: repair the gap now, not in 30 min
                self._db_up = True
                try:
                    async with self.services.db.connection() as conn:
                        await beat(conn, "bot", {
                            "latency_ms": round(latency, 1),
                            "gate_open": self.services.gate_open,
                            "errors_1h": self.services.logger.errors_last_hour(),
                        })
                except Exception as exc:
                    self._log("bot_beat_failed", exc)
            await asyncio.sleep(HEARTBEAT_SECONDS)

    async def _post_notice(self, text: str) -> None:
        channel = self.client.get_channel(self.services.scope.announce_channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(self.services.scope.announce_channel_id)
        await channel.send(text)

    async def _reconcile_loop(self) -> None:
        await self.client.wait_until_ready()
        while True:
            try:
                async with self.services.db.connection() as conn:
                    was_open = self.services.gate_open
                    self.services.gate_open = await advance_gate(
                        conn, self.services.scope, now=datetime.now(UTC), post_notice=self._post_notice
                    )
                if self.services.gate_open and not was_open:
                    self.services.force_verify = True  # content fill
                force = self.services.force_verify
                self.services.force_verify = False
                await self.reconciler.run_once(force_verify=force)
            except Exception as exc:
                self._log("reconcile_failed", exc)
            self.services.wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.services.wake.wait(), timeout=RECONCILE_SECONDS)

    async def _maintenance_loop(self) -> None:
        while True:
            try:
                cleanup_old_logs(self.services.settings.logs_dir, self.services.settings.log_retention_days)
            except Exception as exc:
                self._log("maintenance_failed", exc)
            await asyncio.sleep(MAINTENANCE_SECONDS)

    async def sync_members(self, guild: discord.Guild) -> None:
        try:
            async with self.services.db.connection() as conn:
                for member in guild.members:
                    await store.upsert_member(conn, author_facts(member), joined_at=member.joined_at)
        except Exception as exc:
            self._log("member_sync_failed", exc)
```

- [ ] **Step 7: Start and stop the runtime in `panoptibot/bot/main.py`**

Add these imports:

```python
import asyncio
import contextlib

from panoptibot.bot.runtime import Runtime
```

At the end of `__init__`, add:

```python
        self.runtime = Runtime(self, self.services)
        self._tasks: list[asyncio.Task[None]] = []
```

At the end of `setup_hook`, after `await self._sync_commands()`, add:

```python
        self._tasks = self.runtime.start()
```

Add these methods to `PanoptibotClient`:

```python
    async def on_ready(self) -> None:
        guild = self.get_guild(self.services.scope.guild_id)
        if guild is not None:
            await self.runtime.sync_members(guild)

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await super().close()
```

- [ ] **Step 8: Run the full suite and the compile check**

Run: `uv run python -m unittest discover -s tests -v && uv run python -m compileall -q panoptibot scripts`
Expected: all PASS, compileall silent.

- [ ] **Step 9: Commit**

```bash
git add panoptibot/ops panoptibot/bot tests/test_heartbeat.py
git commit -m "feat: heartbeat, error counter, background runtime with gate and reconcile loops

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 9: `/health`, `/privacy`, `/help`

**Files:**
- Rewrite: `panoptibot/commands/help.py`
- Create: `panoptibot/commands/health.py`, `panoptibot/commands/privacy.py`, `tests/test_commands.py`
- Modify: `panoptibot/bot/main.py` (register commands)

**Interfaces:**
- Consumes: `enforce_command_access`, `enforce_user_command_access` (security.py, unchanged), `read_beats` (T8), `load_gate`, `next_gate_action` (T4), `render_policy` (T4), `store.set_opt_out` (T5), `author_facts` (T7)
- Produces:
  - `format_health(*, now, db_ms: float | None, qdrant_ok: bool, beats: dict, channels: list[tuple[str, bool, int]], gate: str, errors_1h: int) -> str`
  - `opt_status_line(opted_out_at: datetime | None) -> str`
  - Each command module exposes `register(tree, services)`.

- [ ] **Step 1: Write the failing tests `tests/test_commands.py`**

```python
from datetime import UTC, datetime, timedelta
import unittest

from panoptibot.commands.health import format_health
from panoptibot.commands.privacy import opt_status_line

NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


class HealthFormatTest(unittest.TestCase):
    def test_healthy(self) -> None:
        text = format_health(
            now=NOW, db_ms=3.2, qdrant_ok=True,
            beats={"bot": (NOW - timedelta(seconds=30), {}), "reconciler": (NOW - timedelta(minutes=5), {})},
            channels=[("general", True, 1200), ("art", False, 40)], gate="wait_notice", errors_1h=0,
        )
        self.assertIn("postgres: ok (3.2 ms)", text)
        self.assertIn("qdrant: ok", text)
        self.assertIn("bot heartbeat: 30s ago", text)
        self.assertIn("#general: 1200 messages, backfill done", text)
        self.assertIn("#art: 40 messages, backfilling", text)
        self.assertIn("gate: wait_notice", text)

    def test_database_down(self) -> None:
        text = format_health(now=NOW, db_ms=None, qdrant_ok=False, beats={}, channels=[], gate="unknown", errors_1h=7)
        self.assertIn("postgres: DOWN", text)
        self.assertIn("qdrant: DOWN", text)
        self.assertIn("errors (1h): 7", text)


class PrivacyTest(unittest.TestCase):
    def test_status_lines(self) -> None:
        self.assertIn("collected", opt_status_line(None))
        self.assertIn("opted out", opt_status_line(NOW))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_commands.py -v`
Expected: ERROR, `No module named 'panoptibot.commands.health'` (deleted in Task 1).

- [ ] **Step 3: Implement `panoptibot/commands/health.py`**

```python
from __future__ import annotations

import asyncio
import urllib.request
from datetime import UTC, datetime
from typing import Any

import discord
from discord import app_commands

from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.security import enforce_command_access
from panoptibot.ops.heartbeat import read_beats
from panoptibot.scope.gate import load_gate, next_gate_action


def _age(now: datetime, then: datetime) -> str:
    seconds = int((now - then).total_seconds())
    if seconds < 120:
        return f"{seconds}s ago"
    if seconds < 7200:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


def format_health(
    *,
    now: datetime,
    db_ms: float | None,
    qdrant_ok: bool,
    beats: dict[str, tuple[datetime, dict[str, Any]]],
    channels: list[tuple[str, bool, int]],
    gate: str,
    errors_1h: int,
) -> str:
    lines = [
        f"postgres: ok ({db_ms:.1f} ms)" if db_ms is not None else "postgres: DOWN",
        f"qdrant: {'ok' if qdrant_ok else 'DOWN'}",
    ]
    for service in ("bot", "reconciler"):
        lines.append(f"{service} heartbeat: {_age(now, beats[service][0]) if service in beats else 'never'}")
    lines.append(f"gate: {gate}")
    lines.append(f"errors (1h): {errors_1h}")
    for name, done, count in channels:
        lines.append(f"#{name}: {count} messages, {'backfill done' if done else 'backfilling'}")
    return "\n".join(lines)


def _qdrant_ok(url: str, api_key: str) -> bool:
    request = urllib.request.Request(f"{url}/readyz", headers={"api-key": api_key})
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status == 200
    except OSError:
        return False


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    @tree.command(name="health", description="Panoptibot ingestion and storage health (admins).")
    async def health(interaction: discord.Interaction) -> None:
        if not await enforce_command_access(interaction, services.settings, services.rate_limiter):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        now = datetime.now(UTC)
        db_ms = await services.db.ping()
        qdrant_ok = await asyncio.to_thread(
            _qdrant_ok, services.settings.qdrant_url, services.settings.qdrant_api_key
        )
        beats: dict[str, Any] = {}
        channels: list[tuple[str, bool, int]] = []
        gate = "unknown"
        if db_ms is not None:
            async with services.db.connection() as conn:
                beats = await read_beats(conn)
                channels = [
                    (name, done, int(count))
                    for name, done, count in await (
                        await conn.execute(
                            "SELECT c.name, ic.backfill_complete,"
                            " (SELECT count(*) FROM messages m WHERE m.channel_id = c.id)"
                            " FROM ingest_cursors ic JOIN channels c ON c.id = ic.channel_id ORDER BY c.name"
                        )
                    ).fetchall()
                ]
                row = await load_gate(conn, services.scope.version)
                gate = next_gate_action(
                    now=now, approved=services.scope.approved, notice_days=services.scope.notice_days,
                    notice_posted_at=row.notice_posted_at, content_enabled_at=row.content_enabled_at,
                ).value
        text = format_health(
            now=now, db_ms=db_ms, qdrant_ok=qdrant_ok, beats=beats, channels=channels,
            gate=gate, errors_1h=services.logger.errors_last_hour(),
        )
        await interaction.followup.send(f"```\n{text[:1900]}\n```", ephemeral=True)
```

- [ ] **Step 4: Implement `panoptibot/commands/privacy.py`**

```python
from __future__ import annotations

from datetime import UTC, datetime

import discord
from discord import app_commands

from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.security import enforce_user_command_access
from panoptibot.ingest import store
from panoptibot.ingest.discord_adapter import author_facts
from panoptibot.scope.policy import render_policy

DB_DOWN = "Panoptibot's database is unavailable right now. Please try again later."


def opt_status_line(opted_out_at: datetime | None) -> str:
    if opted_out_at is None:
        return "**You:** collected under this policy. `/privacy optout` to stop."
    return f"**You:** opted out since {opted_out_at:%Y-%m-%d}. `/privacy optin` to resume."


class ConfirmView(discord.ui.View):
    def __init__(self, user_id: int) -> None:
        super().__init__(timeout=60)
        self.user_id = user_id
        self.confirmed = False

    @discord.ui.button(label="Yes, opt me out", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            return
        self.confirmed = True
        self.stop()
        await interaction.response.edit_message(content="Opting you out…", view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            return
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing changed.", view=None)


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    group = app_commands.Group(name="privacy", description="What Panoptibot collects, and opting out.")

    @group.command(name="show", description="Show Panoptibot's data policy and your status.")
    async def show(interaction: discord.Interaction) -> None:
        if not await enforce_user_command_access(interaction, services.rate_limiter):
            return
        status = "**You:** status unavailable (database down)."
        try:
            async with services.db.connection() as conn:
                row = await (
                    await conn.execute("SELECT opted_out_at FROM members WHERE id = %s", (interaction.user.id,))
                ).fetchone()
            status = opt_status_line(row[0] if row else None)
        except Exception:
            pass
        await interaction.response.send_message(
            f"{render_policy(services.scope)}\n\n{status}", ephemeral=True
        )

    @group.command(name="optout", description="Stop collection and purge the text of your messages.")
    async def optout(interaction: discord.Interaction) -> None:
        if not await enforce_user_command_access(interaction, services.rate_limiter):
            return
        view = ConfirmView(interaction.user.id)
        await interaction.response.send_message(
            "This purges the text of everything you've written from Panoptibot and removes you from "
            "all per-person features. Continue?",
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if not view.confirmed:
            return
        try:
            async with services.db.connection() as conn:
                purged = await store.set_opt_out(conn, author_facts(interaction.user), True, at=datetime.now(UTC))
        except Exception:
            await interaction.followup.send(DB_DOWN, ephemeral=True)
            return
        await interaction.followup.send(
            f"Done. You're opted out and the text of {purged} messages was purged.", ephemeral=True
        )

    @group.command(name="optin", description="Resume collection of your messages.")
    async def optin(interaction: discord.Interaction) -> None:
        if not await enforce_user_command_access(interaction, services.rate_limiter):
            return
        try:
            async with services.db.connection() as conn:
                await store.set_opt_out(conn, author_facts(interaction.user), False, at=datetime.now(UTC))
        except Exception:
            await interaction.response.send_message(DB_DOWN, ephemeral=True)
            return
        services.force_verify = True  # refill past content on the next pass
        services.wake.set()
        await interaction.response.send_message(
            "Welcome back. Collection resumes now; past messages are refilled shortly.", ephemeral=True
        )

    tree.add_command(group)
```

- [ ] **Step 5: Rewrite `panoptibot/commands/help.py`**

```python
from __future__ import annotations

import discord
from discord import app_commands

from panoptibot.bot.context import ServiceContainer

HELP_TEXT = """**Panoptibot** — this server's cultural observatory and memory.

**Everyone**
• `/privacy show` — what Panoptibot collects, where it's processed, and your status
• `/privacy optout` — stop collection and purge the text of your messages
• `/privacy optin` — resume collection

**Admins** (admin channel)
• `/health` — storage, ingestion, heartbeat and gate status

More is coming once the archive is rebuilt: lore, chronicle, the weekly observer."""


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    @tree.command(name="help", description="What Panoptibot can do.")
    async def help_command(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(HELP_TEXT, ephemeral=True)
```

- [ ] **Step 6: Register the commands in `panoptibot/bot/main.py`**

Change the commands import line to:

```python
from panoptibot.commands import health as health_command, help as help_command, privacy as privacy_command
```

In `setup_hook`, before `help_command.register(...)`, add:

```python
        health_command.register(self.tree, self.services)
        privacy_command.register(self.tree, self.services)
```

- [ ] **Step 7: Run the tests and the compile check**

Run: `uv run python -m unittest discover -s tests -v && uv run python -m compileall -q panoptibot scripts`
Expected: all PASS.

- [ ] **Step 8: Commit**

```bash
git add panoptibot/commands panoptibot/bot/main.py tests/test_commands.py
git commit -m "feat: /health, /privacy (show/optout/optin), new /help

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 10: Watchdog (runs on the GPU host) and nightly backups

**Files:**
- Create: `panoptibot/ops/watchdog.py`, `scripts/watchdog.py`, `tests/test_watchdog.py`, `deploy/backup.sh`, `deploy/systemd/panoptibot-backup.service`, `deploy/systemd/panoptibot-backup.timer`, `deploy/systemd/panoptibot-watchdog.service`, `deploy/systemd/panoptibot-watchdog.timer`
- Modify: `pyproject.toml` (`[project.scripts]`)

**Interfaces:**
- Consumes: `read_beats` (T8)
- Produces:
  - `Check(name, failing, detail)`
  - `evaluate(now, beats: dict | None) -> list[Check]`
  - `transitions(checks, previously_failing: set[str]) -> tuple[list[Check], list[Check], set[str]]`
  - `format_alert(new: list[Check], recovered: list[Check]) -> str | None`
  - `post_webhook(url, text)`
  - Command `panoptibot-watchdog`

- [ ] **Step 1: Write the failing tests `tests/test_watchdog.py`**

```python
from datetime import UTC, datetime, timedelta
import unittest

from panoptibot.ops.watchdog import evaluate, format_alert, transitions

NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def beats(bot_age: timedelta, rec_age: timedelta, errors: int = 0) -> dict:
    return {"bot": (NOW - bot_age, {"errors_1h": errors}), "reconciler": (NOW - rec_age, {})}


def failing(checks: list) -> set[str]:
    return {c.name for c in checks if c.failing}


class EvaluateTest(unittest.TestCase):
    def test_healthy(self) -> None:
        self.assertEqual(failing(evaluate(NOW, beats(timedelta(minutes=1), timedelta(minutes=30)))), set())

    def test_stale_bot_reconciler_and_errors(self) -> None:
        checks = evaluate(NOW, beats(timedelta(minutes=16), timedelta(hours=3), errors=21))
        self.assertEqual(failing(checks), {"bot", "reconciler", "errors"})

    def test_missing_beats_fail(self) -> None:
        self.assertEqual(failing(evaluate(NOW, {})), {"bot", "reconciler"})

    def test_database_unreachable_reports_only_database(self) -> None:
        checks = evaluate(NOW, None)
        self.assertEqual([(c.name, c.failing) for c in checks], [("database", True)])


class TransitionsTest(unittest.TestCase):
    def test_alert_once_then_recover(self) -> None:
        down = evaluate(NOW, beats(timedelta(hours=1), timedelta(minutes=1)))
        new, recovered, state = transitions(down, set())
        self.assertEqual([c.name for c in new], ["bot"])
        new, recovered, state = transitions(down, state)
        self.assertEqual((new, recovered), ([], []))
        up = evaluate(NOW, beats(timedelta(minutes=1), timedelta(minutes=1)))
        new, recovered, state = transitions(up, state)
        self.assertEqual([c.name for c in recovered], ["bot"])
        self.assertEqual(state, set())

    def test_unknown_checks_keep_their_state_while_db_is_unreachable(self) -> None:
        _, recovered, state = transitions(evaluate(NOW, None), {"bot"})
        self.assertEqual(recovered, [])
        self.assertEqual(state, {"bot", "database"})

    def test_format_alert(self) -> None:
        down = evaluate(NOW, beats(timedelta(hours=1), timedelta(minutes=1)))
        text = format_alert(*transitions(down, set())[:2])
        self.assertIn("bot", text)
        self.assertIsNone(format_alert([], []))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_watchdog.py -v`
Expected: ERROR, `No module named 'panoptibot.ops.watchdog'`.

- [ ] **Step 3: Implement `panoptibot/ops/watchdog.py`**

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
import json
import urllib.request

BOT_STALE = timedelta(minutes=15)
RECONCILER_STALE = timedelta(hours=2)
ERROR_LIMIT = 20

Beats = dict[str, tuple[datetime, dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    failing: bool
    detail: str


def _staleness(now: datetime, beats: Beats, service: str, limit: timedelta) -> Check:
    if service not in beats:
        return Check(service, True, f"{service} has never sent a heartbeat")
    age = now - beats[service][0]
    minutes = int(age.total_seconds() // 60)
    return Check(service, age > limit, f"{service} heartbeat {minutes} min ago")


def evaluate(now: datetime, beats: Beats | None) -> list[Check]:
    if beats is None:
        return [Check("database", True, "Postgres is unreachable from the GPU host (bot host down?)")]
    errors = int(beats.get("bot", (now, {}))[1].get("errors_1h", 0))
    return [
        Check("database", False, "reachable"),
        _staleness(now, beats, "bot", BOT_STALE),
        _staleness(now, beats, "reconciler", RECONCILER_STALE),
        Check("errors", errors > ERROR_LIMIT, f"{errors} errors in the last hour"),
    ]


def transitions(
    checks: list[Check], previously_failing: set[str]
) -> tuple[list[Check], list[Check], set[str]]:
    known = {c.name for c in checks}
    new = [c for c in checks if c.failing and c.name not in previously_failing]
    recovered = [c for c in checks if not c.failing and c.name in previously_failing]
    still_failing = {c.name for c in checks if c.failing} | (previously_failing - known)
    return new, recovered, still_failing


def format_alert(new: list[Check], recovered: list[Check]) -> str | None:
    if not new and not recovered:
        return None
    lines = [f"🔴 **Panoptibot problem:** {c.detail}" for c in new]
    lines += [f"🟢 **Recovered:** {c.detail}" for c in recovered]
    return "\n".join(lines)


def post_webhook(url: str, text: str) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps({"content": text}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "panoptibot-watchdog/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10):
        pass
```

- [ ] **Step 4: Implement `scripts/watchdog.py` and register it**

```python
import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from panoptibot.ops.heartbeat import read_beats
from panoptibot.ops.watchdog import evaluate, format_alert, post_webhook, transitions


async def _read(url: str):
    try:
        async with await psycopg.AsyncConnection.connect(url, connect_timeout=5) as conn:
            return await read_beats(conn)
    except (psycopg.Error, OSError):
        return None


def main() -> None:
    load_dotenv(os.getenv("WATCHDOG_ENV_FILE", ".env.watchdog"))
    state_path = Path(
        os.getenv("WATCHDOG_STATE_PATH", "~/.local/state/panoptibot-watchdog.json")
    ).expanduser()
    previous = set(json.loads(state_path.read_text())) if state_path.exists() else set()
    beats = asyncio.run(_read(os.environ["WATCHDOG_DATABASE_URL"]))
    new, recovered, still = transitions(evaluate(datetime.now(UTC), beats), previous)
    text = format_alert(new, recovered)
    if text:
        post_webhook(os.environ["WATCHDOG_WEBHOOK_URL"], text)  # raises: state not saved, retried next run
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(sorted(still)))
    print(f"failing={sorted(still)}")


if __name__ == "__main__":
    main()
```

Add to `[project.scripts]` in `pyproject.toml`:

```toml
panoptibot-watchdog = "scripts.watchdog:main"
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run python -m unittest tests/test_watchdog.py -v`
Expected: 7 PASS.

- [ ] **Step 6: Write the backup script and systemd user units**

`deploy/backup.sh` (then run `chmod +x deploy/backup.sh`):

```bash
#!/usr/bin/env bash
# Nightly Postgres dump, keep 14, mirror to the GPU host. Qdrant is rebuildable and not backed up.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; [[ -f .env ]] && source .env; set +a
dest="${BACKUP_DIR:-$PWD/backups}"
mkdir -p "$dest"
file="$dest/panoptibot-$(date +%F).dump"
docker compose exec -T postgres pg_dump -Fc -U panoptibot_app panoptibot > "$file.tmp"
mv "$file.tmp" "$file"
ls -1t "$dest"/panoptibot-*.dump | tail -n +15 | xargs -r rm --
if [[ -n "${BACKUP_REMOTE:-}" ]]; then
  rsync -a --delete "$dest"/ "$BACKUP_REMOTE"
fi
echo "backup ok: $file"
```

`deploy/systemd/panoptibot-backup.service` (bot host, user unit):

```ini
[Unit]
Description=Panoptibot nightly Postgres backup

[Service]
Type=oneshot
ExecStart=/opt/panoptibot/deploy/backup.sh
```

`deploy/systemd/panoptibot-backup.timer`:

```ini
[Unit]
Description=Run Panoptibot backup nightly

[Timer]
OnCalendar=*-*-* 04:30:00
Persistent=true

[Install]
WantedBy=timers.target
```

`deploy/systemd/panoptibot-watchdog.service` (GPU host, user unit):

```ini
[Unit]
Description=Panoptibot heartbeat watchdog
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=%h/panoptibot
ExecStart=%h/.local/bin/uv run --frozen panoptibot-watchdog
```

`deploy/systemd/panoptibot-watchdog.timer`:

```ini
[Unit]
Description=Run Panoptibot watchdog every 5 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
```

- [ ] **Step 7: Smoke-test the backup against the local compose Postgres**

Run: `BACKUP_DIR=/tmp/pb-backup-test deploy/backup.sh && docker compose exec -T postgres pg_restore --list < /tmp/pb-backup-test/panoptibot-$(date +%F).dump | head -3; rm -rf /tmp/pb-backup-test`
Expected: `backup ok: …`, followed by `pg_restore` header lines (`; Archive created at …`).

- [ ] **Step 8: Commit**

```bash
git add panoptibot/ops/watchdog.py scripts/watchdog.py pyproject.toml tests/test_watchdog.py deploy
git commit -m "feat: external heartbeat watchdog and nightly backups

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 11: Doctor, image, docs, deployment runbook and failure drill

**Files:**
- Modify: `panoptibot/bot/doctor.py`, `scripts/doctor.py`, `Dockerfile`, `.env.example`, `README.md`, `CLAUDE.md`, `tests/test_doctor.py`
- Create: `docs/deploy.md`

**Interfaces:**
- Consumes: `load_scope`, `ScopeError` (T4), `Database` (T2)
- Produces:
  - `check_scope(path) -> DoctorResult`
  - `async check_database(url) -> DoctorResult`

- [ ] **Step 1: Write the failing test (append to `tests/test_doctor.py`)**

```python
class DoctorScopeTest(unittest.TestCase):
    def test_check_scope_reports_invalid_file(self) -> None:
        from panoptibot.bot.doctor import check_scope

        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "scope.toml"
            path.write_text("version = 1\nguild_id = 0\nannounce_channel_id = 0\n", encoding="utf-8")
            result = check_scope(path)
        self.assertFalse(result.ok)
        self.assertIn("guild_id", result.detail)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run python -m unittest tests/test_doctor.py -v`
Expected: ERROR, `cannot import name 'check_scope'`.

- [ ] **Step 3: Extend `panoptibot/bot/doctor.py` and `scripts/doctor.py`**

Append to `panoptibot/bot/doctor.py`:

```python
def check_scope(path: Path) -> DoctorResult:
    from panoptibot.scope.policy import ScopeError, load_scope

    try:
        scope = load_scope(path)
    except (OSError, KeyError, ValueError, ScopeError) as exc:
        return DoctorResult("scope", False, f"{path}: {exc}")
    state = "approved" if scope.approved else "NOT approved (metadata only)"
    return DoctorResult("scope", True, f"v{scope.version}, {len(scope.include)} channels, {state}")


async def check_database(url: str) -> DoctorResult:
    from panoptibot.db.database import Database

    latency = await Database(url).ping()
    if latency is None:
        return DoctorResult("database", False, "unreachable")
    return DoctorResult("database", True, f"{latency:.1f} ms")
```

Replace `scripts/doctor.py`:

```python
import asyncio

from panoptibot.bot.config import load_settings
from panoptibot.bot.doctor import check_database, check_scope, check_writable_directory


def main() -> None:
    settings = load_settings(require_discord=False)
    results = [
        check_writable_directory("logs_dir", settings.logs_dir),
        check_scope(settings.scope_path),
        asyncio.run(check_database(settings.database_url)),
    ]
    for result in results:
        print(f"{result.name}: {'ok' if result.ok else 'FAILED'} {result.detail}")
    if not all(result.ok for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run python -m unittest discover -s tests -v`
Expected: all PASS.

- [ ] **Step 5: Update the `Dockerfile` and `.env.example`**

`Dockerfile`:

```dockerfile
FROM python:3.11-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV UV_CACHE_DIR=/tmp/uv-cache
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md scope.toml ./
COPY panoptibot ./panoptibot
COPY scripts ./scripts
RUN uv sync --frozen --no-dev

CMD ["uv", "run", "--frozen", "panoptibot"]
```

`.env.example`:

```text
# Discord
DISCORD_TOKEN=replace-me
ADMIN_CHANNEL_ID=123456789012345678
GUILD_ID=123456789012345678

# Storage (docker compose reads POSTGRES_PASSWORD / QDRANT_API_KEY; the bot container
# gets DATABASE_URL / QDRANT_URL overridden to the compose hostnames)
POSTGRES_PASSWORD=replace-me
DATABASE_URL=postgresql://panoptibot_app:replace-me@127.0.0.1:5432/panoptibot
QDRANT_API_KEY=replace-me
QDRANT_URL=http://127.0.0.1:6333
ML_DB_PASSWORD=replace-me

# Behaviour
SCOPE_PATH=./scope.toml
SERVER_TZ=Asia/Seoul
LOG_RETENTION_DAYS=30
COMMAND_RATE_LIMIT_COUNT=4
COMMAND_RATE_LIMIT_WINDOW=60

# Backups (deploy/backup.sh)
BACKUP_REMOTE=<gpu-host>:panoptibot-backups/
```

- [ ] **Step 6: Write `docs/deploy.md` (runbook and failure drill)**

````markdown
# Deploying Panoptibot 2.0 (spec 1: Foundation)

Bot host: `<bot-host>`. Training/monitoring host: `<gpu-host>`. Both on Tailscale.

## 1. Retire the v1 deployment (bot host)

```bash
sudo systemctl disable --now panoptibot.service || true
sudo rm -f /etc/systemd/system/panoptibot.service /etc/systemd/system/panoptibot-cleanup.*
sudo systemctl daemon-reload
sudo systemctl disable --now neo4j || true        # v1 graph DB; data left in /var/lib/neo4j
sudo mv /opt/panoptibot /opt/panoptibot-v1        # keep until spec 1 is verified
sudo git clone -b panoptibot-2/foundation <path-to-your-checkout> /opt/panoptibot
sudo chown -R "$USER": /opt/panoptibot
```

## 2. Configure

```bash
cd /opt/panoptibot
cp .env.example .env            # fill DISCORD_TOKEN, ADMIN_CHANNEL_ID, GUILD_ID, passwords (openssl rand -hex 24)
$EDITOR scope.toml              # guild_id, announce_channel_id, channels.include; leave approved = false
```

In the Discord Developer Portal, enable the MESSAGE CONTENT and SERVER MEMBERS intents. PRESENCE is no longer needed and can be turned off.

## 3. Start storage, migrate, check, start the bot

```bash
docker compose up -d postgres qdrant
docker compose run --rm panoptibot uv run --frozen panoptibot-init-db    # expect ml_role=ok
docker compose run --rm panoptibot uv run --frozen panoptibot-doctor     # all ok
docker compose up -d --build panoptibot
docker compose logs -f panoptibot
```

In Discord, run `/health` in the admin channel. Expect `postgres: ok`, `qdrant: ok` and `gate: wait_approval`, plus channels starting to backfill. Content stays `pending`, so only metadata is stored.

## 4. Expose Postgres and Qdrant to the tailnet only

```bash
sudo tailscale serve --bg --tcp 5432 tcp://localhost:5432
sudo tailscale serve --bg --tcp 6333 tcp://localhost:6333
tailscale serve status
```

From the GPU host: `psql "postgresql://panoptibot_ml:<ML_DB_PASSWORD>@<bot-host>:5432/panoptibot" -c 'select service, beat_at from heartbeat'`

## 5. Watchdog on the GPU host

1. In the admin channel, open Edit Channel → Integrations → Webhooks → New Webhook, and copy the URL.
2. On the GPU host:

```bash
git clone <repo> ~/panoptibot && cd ~/panoptibot && uv sync --frozen
cat > .env.watchdog <<'EOF'
WATCHDOG_DATABASE_URL=postgresql://panoptibot_ml:<ML_DB_PASSWORD>@<bot-host>:5432/panoptibot
WATCHDOG_WEBHOOK_URL=<webhook url>
EOF
chmod 600 .env.watchdog
uv run --frozen panoptibot-watchdog          # prints failing=[]
mkdir -p ~/.config/systemd/user
cp deploy/systemd/panoptibot-watchdog.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-watchdog.timer
sudo loginctl enable-linger "$USER"
```

## 6. Backups (bot host)

```bash
ssh-copy-id <gpu-host> && ssh <gpu-host> mkdir -p panoptibot-backups
/opt/panoptibot/deploy/backup.sh
mkdir -p ~/.config/systemd/user
cp /opt/panoptibot/deploy/systemd/panoptibot-backup.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-backup.timer
sudo loginctl enable-linger "$USER"
```

## 7. Failure drill (required before sign-off)

1. Run `docker compose stop postgres`. The bot stays connected and `/health` shows `postgres: DOWN`.
2. Within about 20 minutes, the webhook posts 🔴 for `database`, or for `bot` (stale).
3. Post 3 test messages in an in-scope channel.
4. Run `docker compose start postgres`. Within a few minutes, the 3 messages appear (`select count(*) from messages where created_at > now() - interval '30 minutes'`), and the webhook posts 🟢.
5. Run `docker compose restart panoptibot`. `/health` is healthy again with no duplicate rows.

## 8. Opening the content gate

1. Both admins agree on `scope.toml`, set `approved = true`, commit, then run `docker compose restart panoptibot`.
2. Within 30 minutes the policy is posted to `announce_channel_id`, and `/health` shows `gate: wait_notice`.
3. After `notice_days`, the bot opens the gate on its own (`gate: open`) and runs a verify pass that fills in message content.
4. To change scope later, edit the file, bump `version`, and repeat. Removing a channel purges its data right away.

## Spec 1 is done when

- The full history is backfilled for all in-scope channels (`/health` shows backfill done everywhere).
- The failure drill passed.
- The gate is open under an approved `scope.toml`.
- 7 days of live running pass with no unexplained watchdog alerts.
````

- [ ] **Step 7: Rewrite `README.md`**

````markdown
# Panoptibot

![Panoptibot Logo](public/logo.png)

A self-hosted **cultural observatory and collective memory system** for one small Discord
server: *Observe* the culture, *Understand* context and change, *Remember* the community.

## Status: Panoptibot 2.0, spec 1 (Foundation)

- Postgres is the source of truth; Qdrant is provisioned as a derived index (used from spec 2).
- Lossless ingestion: live events plus a reconciler that uses Discord history as the durable
  queue (resumable backfill, catch-up after downtime, weekly verify for deletions and edits).
- Privacy gate: `scope.toml` is the published policy *and* the enforced config. No message text
  is stored until both admins approve and a notice period passes. Members can `/privacy optout`.
- Reliability: the bot never dies because a dependency is down; an external watchdog on
  the GPU host alerts the admin channel via webhook.

Analysis (episodes, lore evolution, chronicle, culture atlas, models) arrives in spec 2; the
public surface (weekly observer, recall, time capsule) in spec 3. See `docs/superpowers/specs/`.

## Commands

- `/privacy show | optout | optin`: everyone
- `/health`: admins, admin channel
- `/help`

## Run it

See `docs/deploy.md`. Local development:

```bash
uv sync
docker compose up -d postgres qdrant
uv run panoptibot-init-db
uv run panoptibot-doctor
uv run panoptibot
```

## Tests

```bash
export TEST_DATABASE_URL="postgresql://panoptibot_app:<POSTGRES_PASSWORD>@127.0.0.1:5432/postgres"
uv run python -m unittest discover -s tests
uv run python -m compileall -q panoptibot scripts
```
````

- [ ] **Step 8: Rewrite `CLAUDE.md`**

````markdown
# CLAUDE.md

Guidance for Claude Code in this repository.

## What this is

Panoptibot 2.0: a self-hosted cultural observatory and collective memory for ONE Discord server.
Specs: `docs/superpowers/specs/` (1 Foundation, 2 Analysis core, 3 Public surface).

## Commands

```bash
uv sync
docker compose up -d postgres qdrant
uv run panoptibot-init-db          # migrations + panoptibot_ml role (needs ML_DB_PASSWORD)
uv run panoptibot-doctor           # logs dir, scope.toml, database
uv run panoptibot                  # the bot
uv run panoptibot-watchdog         # runs on the GPU host, not the bot host
export TEST_DATABASE_URL=postgresql://panoptibot_app:<pw>@127.0.0.1:5432/postgres
uv run python -m unittest discover -s tests
```

## Architecture

- `ingest/live.py`: Discord events → `ingest/store.py` upserts. Failures are logged, never raised.
- `ingest/reconciler.py`: Discord history is the durable queue (backfill, catch-up, weekly
  verify). `HistorySource` protocol; `ingest/discord_adapter.py` is the discord.py implementation.
- `scope/`: `scope.toml` = policy + config. `content_state_for` decides pending/stored/withheld;
  the gate (`scope/gate.py`) opens content collection after approval and the notice period.
- `db/`: per-operation connections (`Database`), numbered SQL migrations, `panoptibot_ml` role.
- `bot/runtime.py`: heartbeat (60s), reconcile/gate loop (30 min or on wake), log cleanup.
- `ops/watchdog.py`: pure alert logic for the the GPU host watchdog.

## Rules

- Anything downstream (analysis, training, indexing) reads ONLY `v_messages`, `v_reactions`,
  `v_members`. Never read raw tables for content.
- `content`/`raw` must be NULL unless `content_state='stored'` (DB CHECK enforces it).
- Backfilled reactions have `reacted_at = NULL`; never derive time-based labels from them.
- The bot must never crash on a missing dependency: log, degrade, retry.
- New slash command: `panoptibot/commands/x.py` with `register(tree, services)`, register in
  `bot/main.py`, gate with `enforce_command_access` (admin) or `enforce_user_command_access`.
- `experiments/legacy_catboost/` is reference-only; never import it from `panoptibot/`.
````

- [ ] **Step 9: Build the image and run the doctor in it**

Run: `docker compose build panoptibot && docker compose run --rm panoptibot uv run --frozen panoptibot-doctor`
Expected: `logs_dir: ok`, `database: ok`, and for `scope`: FAILED with the repo default zeros. That's expected until deploy-time values are set. Temporarily set `guild_id = 1` and `announce_channel_id = 2` in `scope.toml` to see `scope: ok`, then revert with `git checkout scope.toml`.

- [ ] **Step 10: Final full verification**

Run: `uv run python -m unittest discover -s tests -v && uv run python -m compileall -q panoptibot scripts && git status --short`
Expected: every test PASSes with `TEST_DATABASE_URL` set (0 skipped), compileall is silent, and the only changes listed are this task's files.

- [ ] **Step 11: Commit**

```bash
git add panoptibot/bot/doctor.py scripts/doctor.py tests/test_doctor.py Dockerfile .env.example README.md CLAUDE.md docs/deploy.md
git commit -m "docs: deploy runbook, failure drill, README/CLAUDE.md for 2.0 foundation

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## Spec coverage map

| Spec section | Task |
|---|---|
| §3 Retirements (Copycat, Neo4j, v1 analysis, presence, JSONL analytics, docs/deploy, model file; ml → experiments) | 1 |
| §4 Compose (Postgres, Qdrant, bot), localhost binds, `tailscale serve` | 2, 11 (runbook §4) |
| §4 Roles `panoptibot_app` / `panoptibot_ml` | 2 (POSTGRES_USER), 3 |
| §4 Backups (pg_dump, keep 14, rsync) | 10 |
| §5 Schema, CHECK on content, no FKs, NULL `reacted_at` for backfill | 2, 5 |
| §6.1 Live ingestion | 7 |
| §6.2 Reconciler: backfill, catch-up, verify, content fill | 6, 8 (gate → force verify), 9 (opt-in → force verify) |
| §6.3 Startup never blocks, heartbeat, watchdog, deletion tombstones | 2 (per-op connect), 8, 10 |
| §7.1–7.3 `scope.toml`, policy text, gate steps, scope change purge | 4, 5 (`apply_channel_scope`), 8 (notice posting) |
| §7.2 Opt-out / opt-in | 5 (`set_opt_out`), 9 |
| §7.4 Views as the single enforcement point | 3 |
| §8 `/health`, `/privacy`, `/help` | 9 |
| §9 Settings | 1 |
| §10 Unit, integration, failure drill, done-when | 2–10 tests, 11 (drill, done-when) |
| §11 Spec 2 inputs | not implemented here (by design); `experiments/legacy_catboost/` set up in 1 |

Deviation from the spec: `/privacy` is a slash-command group, so the bare `/privacy` becomes `/privacy show`. Discord can't invoke a group directly.
