# Architecture

Two machines on a private Tailscale network. The bot host keeps the history; the GPU host does the thinking.

```mermaid
flowchart TB
  subgraph host[bot host, Docker Compose]
    bot[bot]
    pg[(Postgres)]
    qd[(Qdrant)]
  end
  subgraph gpu[GPU host]
    night[nightly analysis]
    llm[local models<br>llama-swap, gpuq]
    embed[query embedding]
    wd[watchdog]
  end
  discord[Discord] <--> bot
  bot --> pg
  pg -- filtered views --> night
  night --> pg
  night --> qd
  night <--> llm
  bot -- /recall --> embed
  pg -- heartbeat --> wd
  wd -- alert --> discord
```

## Keeping the history

- **Postgres is the source of truth**: messages, edits, deletions, reactions, members, channels, cursors and
  heartbeats, with Discord's raw payload kept as JSON. Numbered SQL migrations in `panoptibot/db/migrations/`.
- **Nothing is lost while the bot is down.** Live handlers write what arrives. A reconciler treats Discord's
  history as the queue: a resumable full backfill, catch-up after downtime, and a weekly pass that finds edits and
  deletions.
- **It never goes down silently.** The bot starts without its databases and retries. It writes a heartbeat every
  minute; a watchdog on the GPU host posts to the admin channel when a heartbeat goes stale, errors spike or the
  database is unreachable. Postgres is dumped nightly and copied to the GPU host.

## Privacy, enforced in one place

- **The scope is both the policy and the config.** `scope.toml` (a template here; the real one is the gitignored
  `scope.local.toml`) lists the channels, and `/privacy` shows members the policy rendered from it. No message
  text was stored until both admins approved the scope and members had a notice period.
- **Everything downstream reads only the views** `v_messages`, `v_reactions`, `v_members` and `v_channels`, which
  hide out-of-scope channels, deleted messages and opted-out members. The GPU host's database role can read nothing
  else.
- **Derived data follows its sources.** Triggers call `analysis.forget` in the same transaction as a deletion,
  withholding or scope change, and remove or invalidate every derived row and queue the vector for deletion.
  Derived tables hold ids, never message text; a test checks every column.
- **Local only.** Models run on the GPU host. Nothing is sent to an outside API, and nothing has been trained on
  the server's messages. See [privacy](privacy.md).

## Conversations

Every night the GPU host turns new messages into conversations, the unit everything else builds on.

- **Assignment.** Qwen4-35B-A3B reads each channel in order and puts each message into a conversation or starts a
  new one, with structured evidence. It remembers recent conversations by participants and recency, so a reply an
  hour later still finds its thread. Membership stays within a channel; a Discord thread is its own container.
- **Structure.** Messages are embedded with Qwen3-Embedding-4B into Qdrant. Large conversations are split into
  subtopics. Relations between conversations (one continues another, refers back to it, or returns to the same
  subject) are proposed from shared people, similarity and explicit replies, and kept only when the model cites
  messages on both sides.
- **Revisable.** Conversation ids are stable across reruns, with lineage for splits and merges. A weekly
  coherence audit by a second model (GLM-5.3) proposes corrections; admins accept them with `/corrections`, and
  accepted corrections survive every rerun.
- **Schedule.** The nightly run reconciles the last 30 days and continues where it stopped; older history is added
  in approved stages within a fixed nightly budget, through gpuq so other people's GPU work comes first.

`/recall` embeds the question on the GPU host, searches Qdrant within any names and dates in the question, groups
hits by conversation and quotes members live from the views. A small cross-encoder (gte) orders the top 100 on
the GPU host's CPU, and when the local model is free it marks gte's best 30; when gte or the host is unavailable,
the search order stands.

## What it makes

`panoptibot/observer/` runs on the GPU host and writes private files only. Nothing is posted without an admin.

- **Facts and discoveries.** Deterministic weekly facts (volume, the clock, newcomers, reactions, reply pairs,
  milestones), lore statistics (expressions rising against the server's own past, with general word frequency as
  the prior), and discovery families: callbacks, resurfaced phrases, reply habits, rituals, records, repeated
  invitations, reposts, predictions and more. Each carries its values, evidence and method.
- **The screen.** Before anything can be quoted, the local model reads it with its neighbouring messages and
  excludes health, grief, conflict, romance, private details, humiliation and similar material. Two more sampled
  readings follow, and if either names a severe category, the material is out.
- **The Weekly Observer.** Cards: a chart, one observation per chosen conversation with the members' exchange,
  facts as captions filled in from their values. Conversations are chosen by comparison with examples the admins
  liked. A review page shows the evidence beside every card and everything left out.
- **Wrapped.** The same pieces over a year: statistics from the whole archive, screened quotes, captions filled in
  from computed values, charts sized for a phone. No model writes its text.
- **Reports.** Lore Evolution, Chronicle (what mattered at the time against what mattered later), Culture Atlas
  (the reply network and observed behaviour), all bundled into one offline review document.

## Repository

| path | what |
|---|---|
| `panoptibot/` | the bot and the analysis (runtime code) |
| `scripts/` | command-line entry points |
| `tests/` | unit and database tests |
| `deploy/` | systemd units and host scripts |
| `dev/` | checks, the privacy check and git hooks |
| `experiments/` | research, never imported by runtime code |
| `assets/brand/` | the logo |

## Decisions

Settled with the admins; change them only with them.

- One server, one Postgres, local models. Qdrant is an index that can always be rebuilt from Postgres.
- Conversations, not time slices, are the unit of analysis. Membership is channel-local; relations may cross
  channels.
- Derived data keeps structured evidence and provenance, never thinking traces, and follows the deletion and
  opt-out rules of its sources.
- Explicit replies are observations, read from the views, never copied into derived data.
- No heuristic ranking in production where a model is meant to decide. The legacy CatBoost ranker stays in
  `experiments/legacy_catboost/` as a reference.
- Publication needs an admin's approval, item by item. Members' lines carry a publication; generated prose is kept
  short and checked against its evidence.
- Lore statistics compare the server with its own past, using general word frequency as a prior, and call an
  origin "first observed", never "invented".
- Backfilled reactions have no time, so nothing time-based is derived from them.
- A drop in someone's activity is never reported.

## Planned: individual Wrapped

Agreed with the admins on 2026-12-31. Each step of the rollout needs their go-ahead. Built so far: the rows
(`panoptibot/wrapped/build.py`), the drawing (`panoptibot/wrapped/draw.py`) and the private review copies
([wrapped_members](../experiments/wrapped_members/README.md)); the table, the nightly step and the command are not.

`/wrapped period:<week|month|year> palette:<amber|blue|green|rose|violet> mode:<dark|light>` shows a member their
own Wrapped for the last finished period, privately, as one tall image. A period opens once it has ended in the
server's time zone and its Wrapped has been built.

**Building.** A step at the end of the nightly run builds, for each period that closed, one row per member in
`analysis.wrapped`: numbers, member and emoji ids, and the ids of screened quotes and expression references. No
text, names or images are stored. Numbers come first; quotes are added once the screen has run, so a busy GPU only
delays the quotes.

**Contents.**

| block | week | month | year |
|---|---|---|---|
| numbers: messages, active days, busiest day | yes | yes | yes |
| against the member's usual, only when above it | yes | yes | yes |
| hours chart | yes | yes | yes |
| days (calendar) | | yes | yes |
| top custom emoji and sticker | yes | yes | yes |
| who they answered most, who answered them most | yes | yes | yes |
| most reacted message (screened) | yes | yes | yes |
| their expressions (screened) | | yes | yes |
| a distinction among members active enough that period | | yes | yes |
| first message of the year, longest wait for a reply | | | yes |

A quiet period (under 20 messages in a week, 60 in a month) shows numbers and hours only. Nothing negative: no rank
below first, no drop. Only the member's own messages are quoted.

**Drawing.** The bot draws the image with Pillow when asked, from the row and live quote text, in the chosen
palette and mode. Each palette is checked for contrast and colour-blind separation on both backgrounds.

**Sharing.** With `WRAPPED_CHANNEL_ID` and `WRAPPED_SHARE=1` set, a Share button posts the same image, drawn
again, to the wrapped channel, once per member and period, with pings off. The post is recorded and deleted if the
member opts out, together with their rows; `analysis.forget` removes withdrawn messages from stored rows.

**Rollout.** A private review copy of every member's image in every theme; then `/wrapped` for admins; then for
members; then Share.
