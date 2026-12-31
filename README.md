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
  <a href="docs/devlog.md">Devlog</a>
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

Panoptibot is between versions. The 2.0 foundation is deployed (since 2026-12-10), with the watchdog, nightly backups and a passed failure drill.

| Part | State |
|---|---|
| v1 (`master`): Neo4j activity graph, admin analytics commands, Copycat away-replies, CatBoost ranker for `/summary` | Retired on this branch (still on `master`). It has been down since 2026-08-27, when Neo4j stopped and the bot crashed on start. |
| 2.0 spec 1, Foundation: Postgres + Qdrant, lossless ingestion, privacy gate, watchdog | [Designed](docs/superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md) and [planned](docs/superpowers/plans/2026-12-09-panoptibot-2-foundation.md). Implemented: Postgres and Qdrant in Docker Compose, the schema and filtered views, the scope policy and content gate, the ingestion store, reconciler and live handlers, heartbeat and background loops, `/health`, `/privacy` and `/help`, the watchdog and nightly backups, and a doctor that checks the logs directory, scope and database. 99 tests pass against a real Postgres and the Docker image builds. Deployed on 2026-12-10 following the [runbook](docs/operations.md): the gate is open and the history backfill is running, the watchdog runs on the GPU host, nightly backups are mirrored there, and the failure drill passed. |
| 2.0 spec 2, Analysis core: conversations, lore evolution, chronicle, culture atlas, model program | Direction decided ([spec 1, section 11](docs/superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md#11-carried-into-spec-2-decided-2026-12-09-binding-input)), then pivoted to conversations as the base unit. Experimental: the [disentanglement spike](experiments/disentangle/README.md) (local LLM conversation recovery with conversational memory, evaluated on IRC gold and hidden Discord replies), complete. [Roadmap](docs/superpowers/plans/2026-12-16-analysis-core-roadmap.md) accepted and [specified](docs/superpowers/specs/2026-12-17-panoptibot-2-analysis-core-design.md) (2026-12-17): the conversation graph as revisable analytical state, then admin `/recall`. Stage 1 of 4 deployed (2026-12-17, from branch `analysis-core/production`): the `analysis` schema, the GPU-host writer role, privacy propagation to derived data and vectors, run records and analysis health. Stages 2 to 4 deployed (2026-12-17): the conversation graph pipeline with judged relations, admin corrections that survive reruns, a weekly audit that only proposes, and admin `/recall`. It passes the IRC regression gate and two bounded live windows, and is not yet validated on this server's chat (blind labels pending). The last 30 days of all channels are covered (since 2026-12-24) and kept current nightly; the older archive has not started; of the [staged expansion plan](docs/superpowers/plans/2026-12-28-historical-expansion.md), stage 0 (bounded stages, tested on a scratch database) is done and stage 1 is running. First private reports for Lore Evolution (whole history), Chronicle and Culture Atlas (2026-12-27), revised for their methodological limits (2026-12-28). The weekly coherence audit's split proposals were found to be mostly an artefact of how it presents a boundary ([audit probe](experiments/audit_probe/README.md)); the 142 were marked obsolete and the audit now judges boundaries in context (2026-12-28). Migration 008 deployed; expansion stage 1 (October 2026, 69,446 messages, in parallel lanes) runs in the nightly budget from 2026-12-29 (first night: 16,622 messages). Outstanding decisions: [decisions.md](docs/decisions.md). |
| 2.0 spec 3, Public surface: The Weekly Observer, recall, time capsule | The Weekly Observer is [designed](docs/superpowers/specs/2026-12-27-weekly-observer-design.md) and implemented as private drafts on the GPU host (2026-12-27): deterministic facts, a local sensitivity screen, provisional selection, a narrator held to its evidence by a verifier, and a review page. Five retrospective drafts are under the admins' review, frozen as a baseline; the review pages record marks on drafts and reports, prioritised so a review takes minutes, stored as labels (2026-12-28). After the admins judged the writing AI-shaped and overlong (2026-12-29), a [style experiment](experiments/observer_style/README.md) traced it to the voice prompt and the per-item structure and put six alternative versions per week into a blind comparison. The admins approved none of them (2026-12-29) and asked for the editorial architecture to change: a [publication experiment](experiments/observer_wrapped/README.md) establishes each conversation's observation before anything is written and builds issues from cards (exchanges, captioned charts, comparisons, short stories), in four approaches and a bounded comparison of the local models, all in the review bundle. The admins chose approach A (2026-12-30): `observer build` now makes the minimal layout by default (a volume chart, conversations as one observation and the members' exchange, facts as captions filled in from their values), chooses conversations by comparison with the admins' reference examples and facts by interest, novelty and one per family, with no quotas. The same day the screening was found to have applied its excluded line numbers to the wrong lines for quoted facts, and to have let generated descriptions carry excluded material to the writer; both are fixed and the drafts were rebuilt. Nothing is posted; publishing is not authorised. `/recall` narrows by names and dates in the query (deployed 2026-12-28); its coverage count and repeated quotes were fixed. Opportunistic contextual reranking by the local model is deployed (2026-12-30): it never loads the model, declines at once when other work uses it, falls back to the present order, and reads a candidate window that holds up as the archive grows; Qdrant search retries ([evaluation](experiments/recall_eval/README.md)). Most remaining misses are candidate misses, which grow with the archive; two small open-weight rerankers are under bounded evaluation, not deployed. Discovery families (callbacks, reply habits, rituals, records and more, [experiments/discoveries](experiments/discoveries/README.md)) are offered to the private drafts as optional candidates, and a disagreement between screening runs on a severe category now excludes (2026-12-30). A 2026 Wrapped special edition (2026-12-31) is a private draft built from the observation archive with the same screen, captions filled in from computed values and no generated prose ([experiments/wrapped_2026](experiments/wrapped_2026/README.md)); it awaits the admins' review and is not posted. Time capsule: planned. |

Commands: `/privacy show | optout | optin` (everyone), `/health` (admins, in the admin channel), `/help`.

There are no screenshots or example output here yet. v1 replied privately to admins and is down, and 2.0 has
no data. Real output will be added once the foundation is running, never mockups.

## How it works

The 2.0 foundation:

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

```bash
uv sync
cp .env.example .env
docker compose up -d postgres qdrant
uv run panoptibot-init-db
uv run panoptibot-doctor
uv run panoptibot
dev/check.sh        # set TEST_DATABASE_URL to run the database tests too
```

The bot needs the Message Content and Server Members privileged intents. For production, see the
[deployment runbook](docs/operations.md).

## Privacy

What is collected, what is never collected, and how members opt out: [docs/privacy.md](docs/privacy.md).

## Documentation

[Docs index](docs/README.md) · [Architecture](docs/architecture.md) · [Privacy](docs/privacy.md) ·
[Specs and plans](docs/superpowers/) · [Devlog](docs/devlog.md)
