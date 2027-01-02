<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <img src="assets/brand/logo.svg" alt="Panoptibot" width="220">
  </picture>
</p>

<h1 align="center">Panoptibot</h1>

<p align="center">
  A self-hosted cultural observatory and collective memory for one Discord server.<br>
  It watches how a community talks, works out what changed and why it mattered, and remembers it.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/self--hosted-local%20models%20only-4b6fdd" alt="self-hosted, local models only">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="python 3.11+">
  <img src="https://img.shields.io/badge/discord.py-2.7-5865F2" alt="discord.py 2.7">
</p>

<p align="center">
  <a href="#what-it-does">What it does</a> ·
  <a href="#status">Status</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#run-your-own">Run your own</a> ·
  <a href="#documentation">Docs</a>
</p>

## What it does

Panoptibot lives in one friend group's server. It keeps the server's history, reconstructs the conversations in
it, and gives the server back to itself.

- **The Weekly Observer.** A short weekly paper about the server: the week in numbers, the exchanges worth seeing
  again, the expressions that took off, records and callbacks. Members' own lines carry it; the bot adds a caption
  where one helps.
- **Wrapped.** A year (or a month, or a week) of the server in about ten cards and charts: when people talk, the
  custom emoji and stickers everyone reaches for, the server's own vocabulary, who answers whom, records and the
  most reacted messages. Members will get their own with `/wrapped`.
- **Recall.** `/recall when did we plan the trip` finds the conversation, quotes it and links to it.
- **Lore and history.** Which expressions are the server's own, when they first appeared, who picked them up, and
  what came back after months of silence.

Everything runs on hardware the admins own, with local models. No message goes to an outside service, and a
member who opts out is removed from everything, including what the bot has already worked out.

## Status

| | |
|---|---|
| Keeping the history | Live. Every message, edit, reaction and member event in the agreed channels, repaired from Discord's own history after any downtime. Watchdog alerts and nightly backups. |
| Conversations | Live, nightly. The last 30 days are reconstructed every night; older history is being added in stages. |
| `/recall` | Live for admins, reranked by a small model on every question and by a local model when it is free. |
| The Weekly Observer | Private drafts under the admins' review. Nothing is posted yet. |
| 2026 Wrapped | Posted to the wrapped channel on 31 December 2026 at 22:00 KST. |
| `/wrapped` for members | Being built: private review copies of every member's week, month and year, in every theme, await the admins; the command comes after ([architecture](docs/architecture.md#planned-individual-wrapped)). |
| Lore, Chronicle, Culture Atlas, discoveries | Private reports for the admins. |
| Training on the server's messages | Allowed per model (weights stay on the GPU host); nothing trained yet. |

Commands today: `/privacy show | optout | optin` and `/help` for everyone; `/health`, `/recall` and
`/corrections` for admins.

## How it works

```mermaid
flowchart LR
  D[Discord server] --> B[bot<br>keeps the history]
  B --> P[(Postgres)]
  P -- filtered views only --> G[GPU host, nightly<br>conversations, lore,<br>Observer, Wrapped]
  G --> P
  G --> Q[(Qdrant<br>search index)]
  P --> B
  Q --> B
  B -- /recall, /wrapped, posts --> D
```

The bot records what happens and fills any gap from Discord's history, so nothing is lost while it is down. A
second machine with GPUs reads the history through filtered views, rebuilds the conversations every night with a
local language model, and prepares the Observer, Wrapped and reports. Anything that might be published passes a
sensitivity screen first, and the admins approve every publication. More in [architecture](docs/architecture.md).

## Run your own

```bash
uv sync
cp .env.example .env              # bot token, admin channel, passwords
docker compose up -d postgres qdrant
uv run panoptibot-init-db
uv run panoptibot-doctor
uv run panoptibot
dev/check.sh                      # tests and checks; set TEST_DATABASE_URL to a scratch Postgres
```

The bot needs the Message Content and Server Members intents. Production setup, the GPU host and backups are in
[operations](docs/operations.md).

## Documentation

- [Architecture](docs/architecture.md): how it is built and the decisions behind it.
- [Operations](docs/operations.md): setting up, running, recovering.
- [Privacy](docs/privacy.md): what is collected, what never is, opting out.
- [Evaluation](docs/evaluation.md): what has been measured, and how well it works.
- [Research](docs/research.md): what is being explored, what did not work, open questions.
- [Decisions](docs/decisions.md): what the admins have approved and what waits on them.
- [Devlog](docs/devlog.md): the history, newest at the bottom.
- [Contributing](CLAUDE.md#proposing-a-change): the checks a change must pass and how it is proposed and merged.
