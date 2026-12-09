<p align="center">
  <img src="assets/brand/logo.png" alt="Panoptibot" width="200">
</p>

<h1 align="center">Panoptibot</h1>

<p align="center">
  A self-hosted cultural observatory and collective memory for one Discord server.<br>
  It watches how a community talks, works out what changed and why it mattered, and remembers it.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/status-2.0%20in%20development-orange" alt="status: 2.0 in development">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="python 3.11+">
  <img src="https://img.shields.io/badge/discord.py-2.7-5865F2" alt="discord.py 2.7">
</p>

<p align="center">
  <a href="#what-it-does">What it does</a> ·
  <a href="#status">Status</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#run-it">Run it</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="docs/DEVLOG.md">Devlog</a>
</p>

## What it does

Panoptibot lives in a single friend-group server and does three things.

- **Observe.** Every message, reaction and member event in the channels the server agreed to, kept permanently
  in Postgres and rebuilt from Discord's own history whenever the bot was down.
- **Understand.** Groups messages into conversation episodes and follows them over time: which jokes and phrases
  become lore, how they change, which channels and people bring which topics.
- **Remember.** Gives that back to the server: a weekly digest written in the bot's own voice (The Weekly
  Observer), a chronicle of the server's history, and commands to recall what happened.

It runs on hardware the admins own. In 2.0, message text is only stored after both admins approve a published scope and
members have had a notice period, and no message content is sent to outside APIs.

## Status

Panoptibot is between versions. Nothing below the first row is running yet.

| Part | State |
|---|---|
| v1 (`master`): Neo4j activity graph, admin analytics commands, Copycat away-replies, CatBoost ranker for `/summary` | Retired on this branch (still on `master`). It has been down since 2026-08-27, when Neo4j stopped and the bot crashed on start. |
| 2.0 spec 1, Foundation: Postgres + Qdrant, lossless ingestion, privacy gate, watchdog | [Designed](docs/superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md) and [planned](docs/superpowers/plans/2026-12-09-panoptibot-2-foundation.md). Implemented so far: Postgres and Qdrant in Docker Compose, database access, the core schema, the scope policy and content gate, the ingestion store, reconciler and live handlers, the bot's background loops (heartbeat every minute, gate and history reconcile every 30 minutes), and the slash commands `/health` (admins, admin channel), `/privacy show | optout | optin` and `/help`. The watchdog (for the GPU host) and the nightly `pg_dump` backup script exist as code with systemd units under `deploy/`, not yet deployed; the rest is not implemented. |
| 2.0 spec 2, Analysis core: episodes, lore evolution, chronicle, culture atlas, model program | Direction decided ([spec 1, section 11](docs/superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md#11-carried-into-spec-2-decided-2026-12-09-binding-input)). Not specified. |
| 2.0 spec 3, Public surface: The Weekly Observer, recall, time capsule | Planned. Not specified. |

There are no screenshots or example output here yet. v1 replied privately to admins and is down, and 2.0 has
no data. Real output will be added once the foundation is running, never mockups.

## How it works

The 2.0 foundation, as designed:

```mermaid
flowchart LR
  D[Discord server] -- live events --> L[live handlers]
  D -- channel history --> R[reconciler<br>backfill, catch-up, weekly verify]
  L --> P[(Postgres<br>source of truth)]
  R --> P
  S[scope.toml<br>policy and config] --> G{privacy gate}
  G --> P
  P -- v_* views only --> A[analysis and training<br>spec 2, on the GPU host]
  A --> Q[(Qdrant<br>derived index)]
  P --> H[heartbeat]
  H --> W[watchdog on the GPU host] -- webhook --> C[admin channel]
```

Discord's own history acts as the durable queue. Live events are written as they arrive, and a reconciler pages
through history to fill whatever was missed while the bot was down. All later analysis reads only the filtered
`v_*` views, so the privacy scope is enforced in one place. Details: [architecture](docs/architecture.md).

## Run it

The v1 code is gone from this branch. The 2.0 foundation is being built task by task (see the plan), and the
bot currently starts with only `/help`. The 2.0 runbook arrives in the plan's last task (task 11).

```bash
uv sync
uv run panoptibot-doctor        # preflight checks
dev/check.sh                    # tests, compile, entry points, build, doc links
```

Postgres and Qdrant run from Compose (set `POSTGRES_PASSWORD` and `QDRANT_API_KEY` in `.env`, see `.env.example`):

```bash
docker compose up -d postgres qdrant
uv run panoptibot-init-db       # apply migrations; also creates the read-only ML role if ML_DB_PASSWORD is set
```

To run the database tests, export `TEST_DATABASE_URL` pointing at the `postgres` maintenance database on that
server; without it they are skipped.

The bot needs the Message Content and Server Members privileged intents, and `DATABASE_URL` must be set.

## Privacy

What is collected, what is never collected, and how members opt out: [docs/privacy.md](docs/privacy.md).

## Documentation

[Docs index](docs/README.md) · [Architecture](docs/architecture.md) · [Privacy](docs/privacy.md) ·
[Specs and plans](docs/superpowers/) · [Devlog](docs/DEVLOG.md)
