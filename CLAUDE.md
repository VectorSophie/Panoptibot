# CLAUDE.md

Panoptibot: a self-hosted cultural observatory and collective memory for one Discord server. 2.0 foundation is implemented
on `master` and deployed (2026-12-10), with the watchdog and backup mirror on the GPU host. The v1 code has been retired (it remains in git history).

- Map: [docs/architecture.md](docs/architecture.md). State and history: [README](README.md#status),
  [docs/devlog.md](docs/devlog.md). Docs index: [docs/README.md](docs/README.md).
- Specs and plans: `docs/superpowers/` (1 Foundation, 2 Analysis core, 3 Public surface). Decisions there are
  settled; don't reopen them without the user.

## Commands

```bash
uv sync
docker compose up -d postgres qdrant
uv run panoptibot-init-db          # migrations + panoptibot_ml / panoptibot_analysis roles (ML_/ANALYSIS_DB_PASSWORD)
uv run panoptibot-doctor           # logs dir, scope.toml, database
uv run panoptibot                  # the bot
uv run panoptibot-watchdog         # runs on the GPU host, not the bot host
uv run panoptibot-analysis check   # GPU host: analysis role privileges, Qdrant, LLM endpoint (env in .env.analysis)
uv run --extra analysis panoptibot-analysis nightly|backfill|rebuild|audit|serve-embed|stats   # GPU host (spec 2)
uv run --extra analysis panoptibot-analysis observer build --week 2026-W52 | lore [--classify] | chronicle | atlas   # private drafts
uv run --extra analysis panoptibot-analysis notes --file review-notes-2026-W52.json --who NAME   # any review page's file
uv run --extra analysis panoptibot-analysis observer snapshot --name N | second-opinion --week W | build --variant N --week W
uv run --extra analysis panoptibot-analysis backfill --budget 3 --phases ab --from 2026-10-01   # a stage; needs approval
export TEST_DATABASE_URL=postgresql://panoptibot_app:<pw>@127.0.0.1:5432/postgres
dev/check.sh                       # tests, compile, entry points, build, doc links: run before every commit
# TEST_DATABASE_URL must point at a dev or scratch Postgres, never the production database
```

## Rules

- Runtime code is `panoptibot/` and `scripts/`. Research and legacy models live in `experiments/` and are never
  imported by runtime code.
- The repository is public. Nothing about the server goes in it (text, paraphrases, names, headlines, ids, member
  figures, admins' wording); use synthetic examples. Hooks run `dev/privacy_check.py` (install with
  `git config core.hooksPath dev/hooks`); see [docs/privacy.md](docs/privacy.md#this-repository-is-public).
- Never commit runtime state, data or weights: `.env`, `logs/`, `models/`, Discord exports, backups, checkpoints.
  The sdist is an allowlist in `pyproject.toml`; extend it deliberately.
- Docs: say what is implemented, experimental or planned, and never present a mockup, a synthetic example or an
  unmeasured number as real. Synthetic examples are labelled as such.
- Writing style: plain prose, no em dashes, no decorative emoji, little bold.
- When a change alters behaviour or status, update the README status table and add to `docs/devlog.md`.
- Keep mechanical moves and behavioural changes in separate commits.
- New slash command: `panoptibot/commands/x.py` with `register(tree, services)`, registered in `bot/main.py`,
  gated with `enforce_command_access` (admin) or `enforce_user_command_access` (member).
- The bot needs the Message Content and Server Members privileged intents.
- Anything downstream (analysis, training, indexing) reads ONLY `v_messages`, `v_reactions`, `v_members`,
  `v_channels` (names of in-scope channels, migration 007). Never
  read raw tables for content.
- Derived analysis data never holds message text, and every table with message ids or generated text must be
  handled by `analysis.forget` (`tests/test_analysis_privacy.py` enforces the column classification).
- `content`/`raw` must be NULL unless `content_state='stored'` (DB CHECK enforces it).
- Backfilled reactions have `reacted_at = NULL`; never derive time-based labels from them.
- The bot must never crash on a missing dependency: log, degrade, retry.
- Deployment steps are in [docs/operations.md](docs/operations.md). The real scope is the gitignored `scope.local.toml`.
