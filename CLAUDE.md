# CLAUDE.md

Panoptibot: a self-hosted cultural observatory and collective memory for one Discord server. 2.0 is in progress
on `panoptibot-2/foundation`. The v1 code has been retired on this branch (it remains in `master` history), and the 2.0 foundation is being built task by task.

- Map: [docs/architecture.md](docs/architecture.md). State and history: [README](README.md#status),
  [docs/DEVLOG.md](docs/DEVLOG.md). Docs index: [docs/README.md](docs/README.md).
- Specs and plans: `docs/superpowers/` (1 Foundation, 2 Analysis core, 3 Public surface). Decisions there are
  settled; don't reopen them without the user.

## Commands

```bash
uv sync
uv run panoptibot            # the bot
uv run panoptibot-doctor     # preflight checks
dev/check.sh                 # tests, compile, entry points, build, doc links: run before every commit
```

## Rules

- Runtime code is `panoptibot/` and `scripts/`. Research and legacy models live in `experiments/` and are never
  imported by runtime code.
- Never commit runtime state, data or weights: `.env`, `logs/`, `models/`, Discord exports, backups, checkpoints.
  The sdist is an allowlist in `pyproject.toml`; extend it deliberately.
- Docs: say what is implemented, experimental or planned, and never present a mockup, a synthetic example or an
  unmeasured number as real. Synthetic examples are labelled as such.
- Writing style: plain prose, no em dashes, no decorative emoji, little bold.
- When a change alters behaviour or status, update the README status table and add to `docs/DEVLOG.md`.
- Keep mechanical moves and behavioural changes in separate commits.
- New slash command: `panoptibot/commands/x.py` with `register(tree, services)`, registered in `bot/main.py`,
  gated with `enforce_command_access` (admin) or `enforce_user_command_access` (member).
- The bot needs the Message Content and Server Members privileged intents.
