# devlog

One file, newest at the bottom. Decisions, things tried and dropped, and what happened. The current design lives
in [architecture](architecture.md) and the current state in the [README](../README.md#status); this is the history.
The specs and plans it mentions were folded into the topical docs on 2026-12-31 and remain in git history.

## 2026-03, v1: an activity graph

Started as an admin-only analytics bot for one server: Discord events into a Neo4j graph (users, messages,
channels, sessions; sent, replied, reacted, interacted) plus JSONL logs, with `/health`, `/summary`, `/stats`,
`/influence`, `/emoji_culture` and `/graph` answering privately in the admin channel. `/summary` ranked messages
with a CatBoost model trained daily on feedback logs. Plots for activity, emoji use and the interaction graph.

## 2026-05, Copycat and text culture

- Copycat: a member going away could let the bot answer their mentions through a local LM Studio model, with
  guardrails, an audit log and opt-in message history.
- Text culture: every message classified into an archetype (art post, discussion, question, reaction...) by
  rules, caps and punctuation ratios, and phrase extraction into daily logs. Built on it: `/bonds` (pairs and
  LM-written relationship labels), `/culture lore` (trending phrases against a 30-day baseline), archetype rows in
  `/influence`.
- The two deployment documents were merged into `docs/migration-guide.md`.

## 2026-07-18, the feature plan, options A to D

`FEATURE_PLAN.md` listed twenty improvements. Four were built the same day: lookback parameters, `/help` and
aliases (A), a cached ID-to-name resolver (B), `/profile` (C), embeds (D). The rest (search, alerts, sentiment,
topic detection, LLM summaries, auto roles, webhooks, a dashboard) was never started. The plan was dropped in
December in favour of the 2.0 direction; it remains in git history at commit `0dc32ce`.

## 2026-08-27, down

Neo4j stopped on the bot host. The bot required it at startup, so every start failed with `ServiceUnavailable`
on the Neo4j connection. Nothing alerted anyone, and members were not using the bot. `LOG_RETENTION_DAYS=30` then
deleted the JSONL logs, so the event record from before and during the outage is gone. Found on 2026-12-09.

## 2026-12-09, 2.0 direction

Reviewed where v1 overreached. It was an admin dashboard, a chat proxy and a recommender at once, and none of it
was something members looked at. Decided:

- One server. Retire Copycat, Neo4j, presence tracking and the v1 analysis commands. Keep CatBoost only as a
  legacy experimental reference.
- Identity: a cultural observatory and collective memory. Observe, understand, remember. The conversation
  episode is the unit; chronicle and lore evolution are the flagships; the public face is a weekly digest in the
  bot's own voice plus commands.
- Data: full history backfill, kept permanently. 30 days is the analysis window and 7 days the recent window, not
  retention.
- Storage: Postgres as the source of truth, Qdrant as a rebuildable vector index. SQLite was rejected as too
  limiting, pgvector alone as too weak, Cassandra after research as wrong for one server.
- Privacy before content: a published `scope.toml`, both admins' approval and a notice period before any message
  text is stored or used for training.
- Models: fewer and stronger, all treated as candidates to be measured. Heavy work runs on the GPU host.
- Three specs: foundation, analysis core, public surface. Spec 1 written and planned as eleven tasks.

## 2026-12-09, repository cleanup

Before starting the plan, brought the repository in line with the other renewed projects: a README that says what
the bot is and what actually runs, a docs index, this devlog, [architecture](architecture.md) and
[privacy](privacy.md) pages, and `dev/check.sh` for every check. Untracked CatBoost training output that had been
committed, moved the logo to `assets/brand/`, and made the source package an explicit allowlist after finding it
picked up local agent settings. No behaviour changed. The v1 code, `FEATURE_PLAN.md` and the migration guide are
left for plan task 1, which retires them.

## 2026-12-09, v1 retired, bot skeleton reset

Plan task 1. Removed the v1 code: Copycat, the Neo4j graph, analytics, culture, catch-up, bonds, visualization,
text and event modules, their slash commands and tests, the session tracker, the log-cleanup and init-db scripts,
`deploy/`, `FEATURE_PLAN.md` and the migration guide. The CatBoost ranker, its training script and its feature
test moved to `experiments/legacy_catboost/` as reference only; it no longer runs until spec 2 adapts it.
Dropped the Neo4j, CatBoost, matplotlib, Pillow, orjson and networkx dependencies (CatBoost stays in an
`experiments` dependency group). Rewrote the config, logger, context, main and doctor to a skeleton that reads
Postgres and Qdrant settings and serves `/help`; the database, ingestion and privacy gate follow in later tasks.
`docker-compose.yml` and the `Dockerfile` still describe v1 and are replaced later in the plan.

## 2026-12-09, Postgres, Qdrant and the core schema

Plan task 2. `docker-compose.yml` now runs Postgres 17 and Qdrant (both bound to localhost, with the Qdrant API
key required) plus the bot service, replacing the v1 Neo4j file. Added `panoptibot/db/` with a `Database` class
(one short-lived psycopg connection per operation, `ping`), a small migration runner and `001_core.sql` with the
channel, member, message, reaction, cursor, heartbeat and scope tables. A check constraint forbids message
content unless its state is `stored`. The bot does not use the database yet.

## 2026-12-09, Filtered views, the read-only ML role and init-db

Plan task 3. `002_views.sql` adds `v_members`, `v_messages` and `v_reactions`, which drop out-of-scope channels,
opted-out members, bots, deleted messages and anything whose content is not stored. `panoptibot_ml` can read only
those views and `heartbeat`. New `panoptibot-init-db` applies migrations and, when `ML_DB_PASSWORD` is set,
creates or refreshes that role.

## 2026-12-09, Scope policy and the content gate

Plan task 4. `scope.toml` is the committed template (zeros, `approved = false`); the real scope lives in the
gitignored `scope.local.toml`. `panoptibot/scope/policy.py` loads and validates it, decides whether a channel is in
scope and renders the policy notice. `gate.py` is the state machine that keeps message text out of the database until
the scope is approved and the notice period has passed. `notice_days = 0` is allowed (collection starts right after
the notice); negative values are rejected. Nothing calls the gate yet.

## 2026-12-09, Heartbeat, error counter and background runtime

Plan task 8. The bot now runs in the background: a heartbeat row every 60 s (latency, gate state, errors in the last
hour), a gate and reconcile loop every 30 min and a daily log cleanup. The gate step and the reconcile step fail
independently, so a notice that cannot be posted does not stop history ingestion. Failed channels are logged as one
error event per run. With `notice_days = 0` the gate opens in the same pass that posts the notice (changed in the final review fixes, see the 2026-12-09 entry below).

## 2026-12-09, /health, /privacy and /help

Plan task 9. The v1 commands are gone and three 2.0 commands replace them. `/health` (admins, admin channel) shows
Postgres latency, Qdrant, the bot and reconciler heartbeats, the gate state, errors in the last hour and per-channel
message counts with backfill progress. `/privacy show` prints the policy and the caller's status, `/privacy optout`
asks for confirmation and then purges the text of the caller's messages, and `/privacy optin` resumes collection and
triggers a refill pass. Replies to `/health` and `/privacy` are ephemeral. `/help` lists only these.

## 2026-12-09, Watchdog and nightly backups

Plan task 10. `panoptibot-watchdog` reads the heartbeat table from the GPU host and posts to the admin channel through a
webhook when the bot is silent for 15 minutes, the reconciler for 2 hours, more than 20 errors were logged in the last
hour, or Postgres is unreachable. It alerts once per problem and once on recovery, keeping its state in a small JSON
file. `deploy/backup.sh` writes a nightly `pg_dump`, keeps 14 and mirrors them to the GPU host with rsync. Systemd user
units and timers are in `deploy/systemd/`. The webhook URL, database URL and remote path come from environment files
that are not committed. Nothing is installed or deployed yet.

## 2026-12-09, Foundation implemented, not yet deployed

Plan tasks 5 to 7 and 11. Built: the ingest store
(messages, reactions, members, channels, cursors), the reconciler (resumable backfill, catch-up, verify, content fill),
the live Discord handlers, a doctor that checks the logs directory, the scope file and the database, the Docker image
and the deployment runbook in `docs/deploy.md`. All 99 tests pass against a real Postgres. Nothing is deployed and the
failure drill has not been run; the runbook describes both.

What changed from the spec and plan during review:

- Deletes are final. A delete that arrives before its create leaves a content-free marker, so the late create cannot
  bring the message back. Deletions in out-of-scope channels are not recorded at all.
- Opt-out is checked atomically with the save, so a message cannot be stored in the gap after a member opts out.
- Stale replays cannot undo edits or revive reactions that were removed.
- The views are `security_barrier`. A test showed that a cast error in a user query could leak text that the view
  filters out.
- One failing channel no longer stops the reconciler, and the gate and the reconciler fail independently.
- Commands always reply, even when the database is down.
- `/privacy` became `/privacy show`, because Discord cannot invoke a command group directly.
- `/health` shows done or backfilling per channel, not a percentage, because Discord gives no totals.
- The deployed scope lives in the gitignored `scope.local.toml`, selected with `SCOPE_FILE` in `.env`. The committed
  `scope.toml` stays a template.

## 2026-12-09, Final review fixes

Behaviour changes after the whole-branch review:

- Long messages are split. The policy notice for the deployed scope is far over Discord's 2000 character limit, so
  the notice and `/privacy show` now go out as several messages, broken at newlines.
- The gate opens in one call when `notice_days = 0`, and a verify of all history is forced only when the gate
  opens, not at every restart.
- `approved = "false"` (a string) used to open the gate. Scope flags must now be real booleans or the scope is
  rejected.
- A channel the bot cannot list archived threads for no longer stops ingestion of all channels.
- Deleting a channel or thread now marks its messages deleted, including those of its archived child threads (which
  get no event of their own), and purges their content. It is an explicit Discord event, so it is not an inference
  from absence.
- `/health` counts every in-scope channel in `backfill: X/Y`, including one whose fetch always fails and so has no
  cursor.
- The test suite uses a per-run ML role and no longer touches `panoptibot_ml`.
- Log writes that fail (disk full) go to stderr instead of killing a background loop.
- `/health` has a `backfill: X/Y channels done` summary line.
- Commands are registered in the guild from the scope file; `GUILD_ID` in `.env` is gone.
- The runbook says to stop the dev stack and set `COMPOSE_PROJECT_NAME`, and has a restore procedure.

Known follow-up for spec 2: strip opted-out members' IDs from `v_messages.mention_ids` and `reply_to_id`.

## 2026-12-10: Foundation deployed on the bot host

- v1's systemd units were disabled and saved; the v1 checkout moved to `/opt/panoptibot-v1`. Neo4j stays off.
- Production runs from `/opt/panoptibot` as compose project `panoptibot-prod`, on fresh volumes, with the dev stack stopped.
- init-db and the doctor passed; the bot posted the privacy notice, the gate opened, and the history backfill started.
- Freeing disk space for the deploy: the host had 1.7 GB free; old Docker images, the build cache and v1's crash-loop journal were removed.
- Postgres and Qdrant are served to the tailnet only. The tailnet policy needed a grant from the GPU host to the bot host on 5432 and 6333, and the SSH rule moved from `check` to `accept` so the nightly rsync can run unattended.
- The watchdog runs every 5 minutes on the GPU host and posts to the admin channel through a webhook. Its database URL uses the bot host's tailnet IP, because the short MagicDNS name does not resolve there.
- Nightly backups run on the bot host (user timer, lingering on) and are mirrored to the GPU host. A test dump was checked with `pg_restore -l`.
- Failure drill passed: Postgres was stopped for six minutes. The watchdog posted the problem within four minutes and the recovery one run after restart; `/health` answered during the outage with `postgres: DOWN`; a message whose live write failed during the outage was fetched by the reconciler after restart and stored; no duplicate rows.

## 2026-12-15 to 16: conversation disentanglement spike (experiments)

Spec 2 pivoted from time-sliced episodes to conversations as the base unit, decided prototype-first. The spike in
[`experiments/disentangle/`](../experiments/disentangle/README.md) holds the full record; the short version:

- Benchmarks: the Ubuntu IRC disentanglement set (Kummerfeld et al. 2019, CC-BY-4.0) for everything trained or
  tuned. Nothing is trained on Discord content. Discord samples are read only through the views, processed on the
  GPU host, and their content never leaves the lab's private directory.
- Local Qwen4-35B-A3B with thinking, in the DLA+SC formulation, beats every trained model on IRC and is the only
  component that recovers implicit links (96% of IRC implicit links kept, 92 to 97% of hidden Discord replies within
  40 messages). Retrieval-augmented candidates lift IRC long-range recovery from 20 to 60% without more false merges
  (EM F1 60.7).
- Tried and dropped: silence sessions and embeddings as membership; merge diagnostics (failed validation on IRC);
  splitting to enforce smaller conversations; message-level semantic retrieval as the main memory mechanism; the
  Qwen3 reranker on Discord, which is at chance on this server's chat.
- Large conversations are kept when supported: on IRC, Qwen4's 100+ message conversations are 98% pure. Leiden
  subtopics give navigation inside them. On Discord two coherence judges, validated on IRC gold (Qwen4 95.8%,
  GLM-5.3 98.3%), both flag 10 of the 12 conversations of 150+ messages as partly over-merged, while most of 50 to
  149 hold up. Judged boundaries are shown as candidate split points, not applied.
- Conversation-level memory (participant, recency and embedding candidates) finds the right earlier conversation
  far more often than message-level retrieval, but on Discord retrieval augmentation did not measurably raise
  hidden-reply recovery, and the candidate combination learned on IRC does not transfer without refitting.
- Hidden long-range Discord replies are rarely recoverable even with the correct conversation supplied. A follow-up
  diagnosis separated model, prompt and representation: a fuller rendering of history and neutral wording help
  (IRC 30 to 40 of 50, Discord 2 to 5 of 31), GLM-5.3 does no better, and the limit is the target itself (median 3
  words, never naming whom it answers). Explicit reply edges are therefore kept as observations in their own right,
  independent of membership, and distance alone does not decide whether a long-range reply merges or links two
  conversations.
- The spike is complete. The analysis core roadmap (proposed)
  orders the transition: the shared conversation graph and its revisable analytical state first, then the features
  one at a time after the admins review the private report.
- A private report renders Recall, Catch-up, Chronicle, Lore Evolution, Culture Atlas and the Weekly Observer from
  one conversation graph for inspection. Nothing of it is in the repository.

## 2026-12-17: spec 2 written; analysis store implemented (stage 1)

- The admins accepted the roadmap and settled its open decisions:
  - an `analysis` schema written by a restricted GPU-host role;
  - a historical backfill, nightly incremental runs, a rolling 30-day reconciliation and targeted rebuilds;
  - channel-local membership, with threads as their own containers and relations allowed across channels;
  - structured evidence kept, with short-lived one-line reasons and no thinking traces;
  - a blind labelling exercise of about 120 messages, prepared but not blocking.

  Spec 2 records the decisions and the design,
  in four stages ending with admin `/recall`.
- Stage 1, implemented and tested against a scratch Postgres (121 tests), not deployed:
  - Migration 003 adds the `analysis` schema and the `reply_links` and `thread_starts` views. No analysis table
    holds message text.
  - Privacy propagation runs in the database. Statement-level triggers on `messages` forget derived data in the same
    transaction as a deletion, opt-out or scope removal, and invalidate it on edits. Generated text and reasons in
    the affected conversations are cleared, because they may restate neighbouring messages.
  - Insert guards share-lock the source messages, so a message deleted while the pipeline computes is never
    written. The guards take locks in the same order as the bot's deletions, so the two cannot deadlock. Tests run
    both race orders with two connections.
  - A test classifies every text, jsonb and message-id column of the analysis schema, so a later migration cannot
    add derived content that escapes `analysis.forget`.
  - The `panoptibot_analysis` role reads only the three views and writes analysis tables. Column-level grants limit
    its corrections to audit proposals.
  - The bot drains the vector purge queue into Qdrant every 5 minutes. A finished run beats the `analysis`
    heartbeat through a trigger, and `/health` and the watchdog show it.
- `.env.*` files are now gitignored. Before this, only `.env` was ignored, so the `.env.watchdog` file inside the
  GPU host's checkout was not.

## 2026-12-17: stage 1 deployed

- Stage 2 gates corrected before deploying:
  - Explicit reply edges must all be preserved, but their endpoints need not share a conversation. The spike's 316
    of 324 on sample3 is a comparative diagnostic, not a target.
  - The 55.6 threshold is pooled exact-match F1 on the Ubuntu IRC test set, singletons excluded.
  - Bounded samples come before any historical backfill.
- Repository hygiene, before pushing the three branches:
  - `.env.watchdog` was never committed on any ref.
  - No credentials, hostnames, tailnet addresses or emails in the 7,376 added lines.
  - The 17- to 20-digit numbers are hash fragments in `uv.lock`.
  - On the GPU host, counts only: none of the 4,078 sample messages of 25 or more characters appears verbatim, none of
    their 8-word runs, no probe topic and no author name. No benchmark data, labels or private reports are tracked.
- Pre-deploy dump restored into a scratch Postgres with identical counts (405k messages), and mirrored to the GPU
  host.
- Rehearsal on that restored copy:
  - migration in 22 ms;
  - about 15% trigger overhead on a 205k-row bulk update;
  - a whole-channel deletion with `forget` in 3.3 s;
  - rollback (dropping the schema removes both triggers) leaves observations unchanged, and re-applying works.
- Deployed:
  - `init-db` with `lock_timeout=5s` applied 003 and created `panoptibot_analysis`, then the bot was rebuilt;
  - the GPU host's checkout moved to the branch, gained `.env.analysis`, and passes `panoptibot-analysis check`;
  - the nightly timer runs at 04:00 KST, and run 1 beat the `analysis` heartbeat.
- Verified on the live system:
  - heartbeats fresh, live and reconciler ingestion continuing, no errors since the restart;
  - `/health` renders the new lines;
  - the watchdog reports nothing failing;
  - the nightly backup job's dump includes the analysis schema and restores.
- Production now runs `analysis-core/production`, not `master`.

## 2026-12-17: stage 2 implemented; IRC gate and one bounded live window passed

- The pipeline is runtime code in `panoptibot/analysis/`:
  - the assigner is the spike's DLA+SC with conversation memory: the reply parent's conversation, plus the top
    participant and recency candidates of the last 7 days, rendered in full with neutral wording;
  - incremental per-container streams commit each decision with its cursor, stop at a budget and resume;
  - 30-day reconciliation of late and edited messages;
  - backfill phases A and B with a seam rebuild, and rebuilds with stable-id inheritance, lineage and pinned
    assignments;
  - derive steps: vectors into Qdrant, Leiden subtopics, centroid relations and grounded titles, for conversations
    marked `text_stale`;
  - `stats` prints counts only.
- Implementation choices, written into spec 2 (section 6). The amendments landed in commit 591e7a2, whose message
  names only the `--phases` flag.
  - one assignment per transaction instead of batches of 50;
  - nightly assigns only containers a backfill started, so the timer is safe before validation;
  - the GPU steps run as their own gpuq job;
  - graph steps re-embed in the spike's format in memory, so no conversation-level vector outlives its messages.
- Not built yet: the weekly GLM audit. It writes proposed corrections, so it moves to stage 3 with them.
- Migration 004 (the backfill seam and phase B cursor) deployed with a pre-deploy dump and `lock_timeout`. The bot
  was rebuilt and restarted; its heartbeats and ingestion were normal afterwards.
- IRC regression gate (`prod_check.py irc`, the production code unchanged, Qwen4-35B-A3B FP8 thinking through
  llama-swap):
  - pooled exact-match F1 59.5 (P 59.2, R 59.7) on 5,000 messages; the threshold is 55.6 and the spike's plain
    window reached 56.6;
  - 5,404 calls, 0 retries, 37.7M prompt tokens, 39 minutes at 10-way concurrency;
  - the code executed was 263bb4a. The harness of that commit stamped the commit at the end of the run, after the
    checkout had moved; this is fixed, and the result file is corrected.
- Pinned Discord samples. These are diagnostics without gold. Reply counts come from `prod_check`, which counts 326
  replies on sample3 where the spike's `reply_check.py` counted 324.
  - sample3: replies kept in their parent's conversation 326/326, the spike's Qwen4 run 321/326 by the same count.
    The long-range bins are 4/4, 3/3 and 5/5 (spike 2/4, 0/3, 1/5). 44 conversations (spike 54). ARI against the
    spike's run 81.1.
  - sample1: 150/150 (spike 149/150), 24 conversations (spike 22), ARI 46.9.
  - sample2: 20/21 (spike 20/21), 10 conversations, ARI 83.0.
  - The sample harness first multiplied ARI by 100 twice. That is fixed, and the saved private results are corrected.
- One bounded live window: the busiest channel of the last 3 days, phase A only, a 2-hour budget.
  - 686 messages: 623 joins, 62 new, 1 ambient. 63 conversations; the largest has 101 messages.
  - No schema retries and no `reply_elsewhere`.
  - All 127 explicit replies with both ends assigned appear in `reply_links` (the mandatory check), and all 127
    share a conversation.
  - Derived: 46 titles, all with valid evidence; 166 subtopics; 27 `continues` and 3 `related_topic` relations; 686
    vectors.
  - Cost: 25 minutes of wall time (732 LLM calls, 4.3M prompt tokens) and a 38-second gpuq derive job at 11.5 GiB
    peak.
  - The channel's 204k older messages (phase B) are untouched. The nightly now keeps this one channel current.
- Found during validation:
  - llama-swap answers 429 when a model is at its per-model limit (10). The client now waits out 429s for up to an
    hour instead of failing after the spike's 8-minute schedule.
  - 27 of 30 relations in one busy channel are `continues`. The spike's rule only needs shared participants and a
    30-minute gap, which a small server meets easily. Worth reviewing with the labels.
- Status: validated on IRC only. Nothing is described as validated on this server's chat until the blind labels
  are scored. The full backfill has not started.

## 2026-12-17: stages 3 and 4 (relations, corrections, audit, `/recall`); second live window; 30-day expansion

The admins put recent coverage and usable features ahead of the full archive.

- Relations reworked (migration 005), because 27 of 30 relations in window 1 were `continues`:
  - Shared participants within a week, similarity above the spike's cut and explicit cross-conversation replies
    now only nominate candidates, at most three per conversation.
  - Qwen4 judges each candidate from excerpts of both sides. It may type the pair `continues`, `references` or
    `recurring_topic` only by citing messages on both sides. Otherwise the pair stays `similar` if it came through
    similarity, or is dropped. A conversation may have no relations.
  - Explicit cross-conversation replies stay observations in `reply_links`, not relations.
- Why every explicit reply sat in its parent's conversation: the assigner chooses, and nothing enforces it.
  - `assign()` keeps the model's choice and only flags a different choice as `reply_elsewhere`.
  - The prompt always shows the parent's conversation, either in the window or from memory.
  - The model does place replies elsewhere: 1 of 21 on sample2, 5 of 326 in the spike's sample3 run, and in a
    database test of the pipeline.
  - In window 2, the parent's conversation was in the shown window for 347 of the 357 replies with a parent.
- Corrections (migration 006, `/corrections`): merge, split, move, relate, unrelate and keep, by message ids or jump
  links.
  - `analysis.apply_correction` pins the assignments a correction touches and writes lineage.
  - Every run calls `analysis.reapply_corrections`, so accepted corrections survive reruns and rebuilds. Tests
    cover this.
  - The GPU-host role can only propose. Admins accept or reject proposals with `/corrections list`.
- Weekly audit (`panoptibot-analysis audit`, Sunday timer, a two-GPU gpuq job): GLM-5.3 with the spike's judge
  prompt.
  - It judges subtopic boundaries of conversations of 150 or more messages, and same-channel `continues` pairs
    under six hours apart.
  - It writes audits and proposed splits or merges only.
  - It has not run yet. No conversation has reached 150 messages, and GLM needs both GPUs, which unmanaged
    processes of another user currently hold.
- `/recall` (admin):
  - An embedding service on the GPU host's CPU embeds the query. It runs Qwen3-Embedding-4B, loads on demand,
    listens on loopback only and logs no queries.
  - Qdrant returns nearest messages filtered by channel and date. Hits are grouped by current conversation or
    subtopic. Cards quote live from `v_messages` with jump links and related conversations.
  - The bot reaches the service through an SSH sidecar (`embed-tunnel`). The tailnet allows only SSH to the GPU
    host, and the bot host's firewall drops container-to-host traffic, so a host-side tunnel was unreachable.
  - Smoke test with three synthetic queries: 2.1 to 2.3 seconds end to end. A warm embedding takes 0.7 seconds, and
    a wrong token is refused.
- Window 2: chosen for a different pattern from window 1.
  - It is the third-busiest channel of the last 30 days: 1,302 messages from 9 authors in 139 short sessions,
    against window 1's dense single channel.
  - Phase A, 30 days, run 3: 1,148 joins, 132 new, 22 ambient, 1 schema retry.
  - The run's relation judging also re-judged window 1 under the new rule. Of 199 candidates judged, 2 became
    `continues`, 2 `references`, 3 `recurring_topic` and 123 `similar`; 69 were dropped and none was ungrounded.
  - 347 explicit replies were in `reply_links`, all in their parent's conversation, with none placed elsewhere.
  - Cost: 1 hour 52 minutes of wall time, 1,642 LLM calls and 8.4M prompt tokens. Assignment took about
    3.5 seconds per message against window 1's 2.1, because another user's unmanaged jobs keep both GPUs at 100%.
  - The derive job waited about five minutes in gpuq for the GPU held by the run's own idle Qwen4. Runs now unload
    the model they loaded when derive waits more than two minutes.
- The private report (`experiments/disentangle/prod_report.py`, GPU host only) shows the production graph:
  - conversations with titles, members and subtopics;
  - reply edges and judged relations with their cited excerpts;
  - sample1 side by side with the spike, with differing memberships highlighted;
  - the largest, fragmented and ambiguous conversations.
- Window 1's 3-day container was reset so that the expansion restarts it at its 30-day seam.

## 2026-12-27: state recovered, two reliability fixes, the Weekly Observer as private drafts, first product reports

State, verified rather than remembered:

- The bot, Postgres, Qdrant and the embedding tunnel have been up since the last deploy, with nightly backups.
- The 30-day expansion finished on 2026-12-24. 99.3% of the last 30 days is assigned (27,652 of 27,837 messages),
  and nightly runs take 20 to 35 minutes. That is 8.6% of the whole archive (35,637 of 414,074 messages). The older
  archive is untouched.
- `/recall` works end to end.
- The weekly audit's first attempt failed (the model server answered 500). The second wrote 43 audits: 39 of the 40
  conversations of 150 or more messages were judged over-merged, with 142 proposed splits and 2 merges, all pending.
  - Those conversations are single dense sessions (median 3 hours, one session, about 6 people) holding 24.7% of
    all messages.
  - 83 of the 142 splits would each cut three or more explicit replies.
  - This looks like topic drift within one sitting rather than merged sittings. Proposals stay proposals, and the
    Observer presents large conversations by their level-1 subtopics.

Reliability fixes, deployed:

- Run 11 failed when one per-container database connect over the tailnet timed out. Connects now retry with
  backoff, and a container that still fails is left for the next run.
- Run 7 ran 2.3 hours past its 3-hour budget while its derive job waited in gpuq for a GPU held by other jobs. A
  derive job that has not started by the deadline is withdrawn, and the next run catches up.

Migration 007, deployed: `v_channels` (names of in-scope channels) for the analysis and ML roles.

The Weekly Observer, private drafts (design,
`panoptibot/observer/`):

- Deterministic facts, the local sensitivity screen, the entertainment read, provisional selection, a narrator held
  to its evidence by a verifier, charts, Discord messages and a review page. Nothing is posted.
- Five weeks built in order (2026-W48 to W52), so each saw the issues before it. For W48 to W51:
  - 191 to 297 candidates a week, 90 to 147 of them quotable;
  - the screen kept out 34 to 62 a week (32 to 42%), mostly romance or sexual content and humiliation;
  - 9 items selected a week (8 in W50), with no item repeated across issues (44 distinct);
  - 6 to 9 of 10 sections passed the verifier first time and 9 or 10 after one rewrite;
  - 650 to 810 words, about 5.5 minutes and 130 to 210 local LLM calls per issue once the model is loaded.
- The verifier caught real problems on the first attempt: numbers not among the item's values, and a member named
  who was not part of the item.
- The first W52 rebuild came back empty: the whole-issue call returned no valid JSON (thinking ran out of tokens).
  The writer now retries without thinking, then writes section by section.
- Not yet judged, and model judgements are not a substitute: humour, whether members would recognise their week,
  and the screen's false negatives. These need the admins.

Lore Evolution (`lore.py`, `panoptibot-analysis lore`): term statistics over the whole history, 62 weeks, about
30 seconds with no model.

- Spec 1 suggested weighted log-odds with an informative prior. Its z-score buried newly coined terms: an invented
  word adopted by three people scored below "house", because a term with no past uses gets a variance dominated by
  the prior. Rise is now the Poisson surprise under the rate the server's past predicts (wordfreq as the prior), and
  specificity separates the server's own expressions from ordinary words. Log-odds stays where every term has
  background uses (members' distinct words in the Atlas).
- 1,085 expressions qualify as distinctly the server's: 592 active, 380 dormant, 49 revived, 64 extinct. The count
  probably includes internet slang that wordfreq underrates. The admins' look at the top 80 will set the threshold.
- Korean and Chinese terms get a neutral prior, because wordfreq would need mecab and jieba. This is a stated
  ceiling.

Chronicle (`chronicle.py`, `panoptibot-analysis chronicle`): prominence at the time against later significance as
of a date.

- 140 of 2,398 conversations already have later evidence. The Spearman correlation between prominence and
  significance is 0.23, so they measure different things.
- 4 sleepers under a relative bar.
- A test caught week-granular counts leaking uses from after the as-of date into significance. Later uses are now
  counted per message, strictly before the as-of date and outside the conversation itself.

Culture Atlas (`atlas.py`, `panoptibot-analysis atlas`): the monthly reply and mention network, and observed
behaviour per member with sample sizes (15 months, 32 members, 14 with small samples). Behaviour, never character.
Topic clustering, where the earlier demonstrations over-merged, is not in this version.

Recall, known-item evaluation (`experiments/recall_eval`): 120 conversations, 360 queries written by the local
model (paraphrased gist with no copied 4-word phrase, fragment, who and when), recall@4:

| system | gist | fragment | who and when | all |
|---|---|---|---|---|
| dense (production) | 0.658 | 0.975 | 0.367 | 0.667 |
| dense, top-3 aggregation | 0.633 | 0.592 | 0.375 | 0.533 |
| BM25 | 0.375 | 0.992 | 0.167 | 0.511 |
| hybrid (rank fusion) | 0.592 | 0.983 | 0.358 | 0.644 |
| hybrid, LLM-parsed filters | 0.592 | 0.983 | 0.492 | 0.689 |
| dense, LLM-parsed filters | 0.658 | 0.975 | 0.525 | 0.719 |
| dense, rule-parsed filters | 0.658 | 0.958 | 0.542 | 0.719 |

- Fragments are at the ceiling and do not separate systems.
- Lexical fusion hurts paraphrases, and top-3 aggregation lets large conversations crowd out the rest.
- Parsed people and dates are the one clear gain, and a deterministic parser matches the local model's. It is now
  in `/recall`, which tells the admin when results were narrowed, with a fallback when narrowing leaves nothing.
  Committed, not yet deployed to the bot.
- A third of paraphrased queries still miss. The next candidate is matching queries against conversation titles and
  descriptions as well as messages.
- All of this is synthetic queries. Real admin questions are still needed.

The W52 rebuild, after the writer fallback, passes 10 of 10 sections.

Model program: proposals. Training on Discord content
still needs the admins' decision (roadmap principle 7).

Mistake: while checking the first issue, a stats script printed a verifier problem message that contained a
member's display name. Problem messages are now summarised by type only.

## 2026-12-28, the audit probe, the expansion plan, and the reports' limits

`/recall` narrowing deployed (no migration), with a fix: the container started with `uv run --frozen`, which synced
the dev dependency group at every start and now downloaded the plotting libraries; it starts with `--no-dev`.
Verified in the running container through the registered command (access refused for a non-admin and outside the
admin channel; plain, narrowed and fallback queries each return four cards). Previous images are tagged for
rollback.

The coherence audit ([audit probe](../experiments/audit_probe/README.md)). Its 142 split proposals move topical
clusters that interleave with the rest of a sitting: 141 of 142 are not contiguous in time (median 28 switches),
the median gap before the moved set is 10 seconds, every moved author also stays, and 124 cut explicit replies. The
audit shows its judge 8 messages of one subtopic and 8 of the next with everything between hidden. On 397
boundaries drawn that way, the local model said "separate" 235 times; shown the same boundaries in order with reply
links, 20 times. Both presentations pass the controls (separate conversations: 58 and 60 of 60; midpoints of one
sitting: 3 and 4 of 60). None of the proposals were accepted. The probe recommends a contiguous presentation, no
coherence audits on backfilled history, and a deterministic sitting layer beside the partition, among overlapping
structures (sitting, conversation, subtopic, historical thread, event).

Historical expansion: a staged plan from measured runs
(2,300 to 2,550 messages an hour uncontended; one channel holds half of the 378,617 unprocessed messages and is
assigned sequentially; about 60 to 100 nights at the current budget; Qdrant about +4.5 GB on a bot host with 19 GB
free). Phase B can only start at a channel's oldest message today, so stages need a bounded `--from`. Not started.

The editorial pipeline (design, section 6):
nine items come from fixed budgets (4 incidents, 5 facts) that always fill; lengths come from the prompt. The
checker verifies numbers in digits, double-quoted lines, display names and style, not claims about relationships,
causes, history or totals (81 of 254 sentences contain nothing it examines). W48's short whole-issue reply (3 of 10
items) did not reproduce in eight repeats, but two of eight thinking replies hit the 12,000-token cap, now 24,000,
and each whole-issue call now records its finish reason and section counts.

The reports (design, section 7):
- Lore: origin evidence per expression and the local model's reading of whether it is known outside the server
  (490 of 1,077 read as internet slang, 266 unknown to it); adoption order replaced by an exposure test (2.6 times
  the adoption rate when exposed, observational).
- Chronicle: significance within a fixed 14-day horizon; a sleeper needs two independent pieces of evidence, which
  leaves none (every earlier sleeper rested on one model-judged relation).
- Atlas: ties as lift over activity; changes against each member's own baseline (53 member-months).

Review: each draft's page records marks (verdict, funny, accurate, missed by the screen, notes; right or wrong for
each screened-out candidate, now shown collapsed), saved as a file and stored with `observer notes` as labels. A
private index links the drafts and reports, and a copy of the HTML pages is on the bot host for local review.

## 2026-12-28, later: approvals carried out, review made lighter, stage 0

The admins began reviewing the drafts and approved the audit changes and expansion stage 0. Decisions, approvals
and reviews now live in one record: [decisions.md](decisions.md).

- Baseline: the five drafts are frozen as `baselines/2026-12-27-first-drafts` before anything else changes them.
  Variants are built beside them (`observer build --variant`), and the privacy refresh covers both.
- Audit: the 142 split proposals are obsolete, with their previous status and the reason kept in each row; the
  coherence audit judges each boundary with the 16 messages either side in order and reply links.
- Stage 0: `backfill --from DATE` runs phase B in bounded stages and moves the seam down after each; phase B without
  it is refused. A rebuild makes proposals about the conversations it changed obsolete (migration 008, not yet
  deployed; the code skips it until then). Drafts record where a rebuilt conversation went. Tested on the scratch
  database.
- Review: marks for the issue as a whole (captures the week, narrator, humour, too much screening, missing
  incidents), per section (uninteresting, repetitive, facts right but interpretation wrong), near misses, Lore
  readings (about thirty expressions first, where the model's reading and the origin evidence disagree), Chronicle
  events and an Atlas note. Screened-out material is ordered by a second, sampled screening opinion and by
  judgement-call categories, ten per issue first. Import was checked against a temporary copy of the real drafts
  with synthetic marks, which was then deleted; no label was stored in the real drafts.
- The second screening opinion has not run: both GPUs were busy (an admin's job and another user's vLLM).
- The verifier now checks numbers written as words; on the frozen baseline it flags 6 of 47 passing sections.
- Recall: `experiments/recall_eval` scores the admins' own queries from a private file. The two queries mentioned in
  the admins' message did not arrive with it.
- Storage, investigated without changes: Docker uses about 4 GB; Timeshift snapshots the root filesystem daily,
  Docker volumes included, and holds 40 GB. Excluding `/var/lib/docker` from it is the recommendation.

## 2026-12-28, evening: migration 008, storage, stage 1 armed, Recall's first real failures

- Migration 008 deployed after a dump verified by restoring it into a throwaway Postgres (identical table counts)
  and mirroring it. Ingestion, `/recall` (with its two fixes), access checks, doctor and the corrections all checked
  after the restart.
- Recall fixes: a message could appear twice in a card when two hits were adjacent (excerpts now merge); coverage
  read "169 of 166" because it counted containers whose channels left scope (both now count only containers with
  visible messages).
- Storage: only the two production database volumes hold application data. Postgres is covered by the nightly
  dump; Qdrant is re-created from the database by any derive run, so neither needs Timeshift. The exclusion needs
  root and is left for the owner. The uv cache and the Docker build cache were cleared (5.7 GB freed; 90% used,
  24 GB free).
- Performance: backfill nights averaged 1.5 LLM calls in flight of 8 allowed, because the largest channel is
  assigned one message at a time. Large stage windows now run as parallel lanes cut every 14 days and stitched by
  boundary rebuilds. Prefix caching gains little without changing the validated prompt.
- Stage 1 (October 2026 to the boundary, 94 containers, 69,446 messages, the largest channel in 4 lanes) is armed
  in the nightly unit from 2026-12-29, after the incremental run and within its 3-hour budget, with a pause file and
  skips when the nightly run fails or the budget is spent.
- Recall: the admins' two queries are recorded privately as a paired regression (a slang word found both incidents;
  a paraphrase found neither). The trace shows both incidents among production's candidates at ranks 15 and 16, with
  the slang message about 8,000th for the paraphrase. Pooled windows, reply passages, subtopics and conversations
  all scored below single messages on the benchmark (0.52, 0.47, 0.52, 0.30 against 0.67 recall@4). A contextual
  reranking comparison with 60 synthetic event-level queries is ready and waits for a free GPU.
- Observer: all five headlines are three-part lists; the writer never saw earlier headlines. It now does, and is
  asked for one-subject headlines; variants will be built beside the frozen baseline. An offline, self-contained
  review document (`review-bundle.html`) holds every draft, report and audit case with per-page marks and one save.
- GPU work (second screening opinion, reranking, headline variants) waits in a guarded runner: both gpuq slots were
  held by an admin's own jobs.

## 2026-12-29, the Observer's writing, reranking results, stage 1's first night

- The admins read the drafts and found the writing AI-shaped, overproduced and too long, with a list of habits to
  drop. Six versions of each frozen week were written from the same selected items (understated, cohesive recap,
  quote-led, new guide in the old structure, old voice in the new structure, recap without reasoning). Habits were
  counted two ways, by regular expression and by the local model's reading. The voice prompt is the largest cause,
  the per-item structure the second (it restates the charts and keeps the reversals), and reasoning is not a
  cause. The versions are in a blind comparison page in the review bundle; production is unchanged until the
  admins choose. The new style guide follows the admins' list and the `write-like-a-person` skill, with no example
  passage to imitate.
- Verifier fix: style checks applied to quoted member lines, so quoting a line with two exclamation marks failed
  the section. They now apply only to the writer's words.
- Contextual reranking for `/recall` (run 2026-12-28): better on every set, worse on none, and the admins' missed
  paraphrase now finds its incident first. The second screening opinion also ran (61 kept-out candidates found
  publishable in at least one repeat).
- Expansion stage 1, first night: 16,622 of 69,446 messages in 2 h 36 min in 12 lanes, after a normal nightly run.

## 2026-12-29, later: discovery before narration, card layouts, reranking integrated

- The admins reviewed the style comparison and approved none of it; plain came closest. They asked for the
  editorial architecture to change. A [publication experiment](../experiments/observer_wrapped/README.md) finds
  each conversation's specific observation before anything is written (Qwen4, then a grounding check and the
  verifier), and builds issues from cards: exchanges as written, captioned charts, comparisons, developments,
  resurfaced messages, statistics, short stories. Four approaches on the same frozen input (minimal,
  discovery-driven, casual editorial, ranked by pairwise comparison), with short display labels for members, are
  in a new formats comparison page in the bundle, each also shown as Discord messages. Two of them stay under 100
  generated words a week. Discovery's absolute ratings barely discriminate (198 of 210 kept at strength 2), which
  is why one approach ranks in pairs.
- The comparison's defects were traced. Prose generated inside JSON strings stops where an unescaped quotation mark
  closes the string (a synthetic probe: 5 of 20 cut off as JSON, none as plain text), and once the model wrote
  `11` for quotation marks. The page still showed failed paragraphs. W52's original was built six hours before the
  week ended and missed 631 messages; `headlines-v2` was a full rebuild, not a matched comparison. Fixes: plain-text
  LLM calls for prose with quotations filled in by code, a cut-off check in the verifier, failed cards hidden and
  counted, an input check on both comparison pages, and `observer build` refuses a week that has not ended.
- A bounded model comparison on ten frozen conversations and two weeks of stories: Qwen4, DeepSeek-V4.1-Flash
  (through llama-swap, which reserves both GPUs with gpuq), GLM-5.3-Flash and MiMo-V2.6-Flash (both run as gpuq
  jobs of their own, since their llama-swap entries bypass gpuq). Results and the page are in the experiment.
- `/recall` reranking is implemented behind `RECALL_RERANK` (off) with a fallback to the present order, and measured
  through the production path: with stage 1's history the admins' missed incident had slipped to rank 24, so the
  window is now 30, which finds it first; 4 to 6 seconds a query when the model is idle, instant fallback when it is
  not loaded, mostly fallback under heavy use of the model.
- Screening: nothing in any stored issue or variant draws on kept-out material. The 61 second-opinion disagreements
  are spread over every category (43 split one of two); no change to the screen before the admins' marks.

## 2026-12-30, approach A in production, reranking deployed, a screening bug

- The admins chose approach A (minimal) as the Observer's direction and approved opportunistic reranking for
  `/recall`. Decisions and their state are in [decisions.md](decisions.md).
- `/recall` reranking is deployed. Before that: the GPU host's service now declines at once when other work uses
  the model (vLLM's own request counts, read from the backend port, which cannot load a model), Qdrant search
  retries transient failures up to three times, fallbacks name their reason, and each query writes a metrics record
  without its text. Permissions, filters, fallback order, concurrency and recovery (service stopped, Qdrant
  connections dropped, model unloaded) were checked through the production code path against a test instance.
- Retrieval at depth over growing slices of the archive, same queries and labels: under the production order the
  admins' missed incident falls from 13 to 24 as the index doubles, and most misses are candidates the reranker
  never sees (17 of 18 who-and-when, 28 of 33 event). Reciprocal rank fusion over a conversation's hits holds up as
  the archive grows but loses exact quotations; the two interleaved keep both, and the reranker now reads that
  window (who and when 0.55 to 0.575 at 4, events 0.283 to 0.326, the rest unchanged). No reranking model is on the
  GPU host, so a cheap always-available reranker waits on a download decision.
- Captions: a W48 return after several months was called a first message because the templates were keyed on the
  fact's kind. They are keyed on the fact's identity now, in production, with a synthetic case per identity; the
  audit found five more facts captioned wrongly or dropped, and a `year_ago` fact citing an older message.
- Screening: for a fact quoting one message, the screen's excluded line numbers were applied to the wrong
  numbering, so excluding the quoted message excluded nothing. Four sections of the original drafts quoted such a
  message, two of them among the three cases the admins named; the third case leaked through generated descriptions,
  which the editor's read and the writer saw. The 2026-12-29 entry above ("nothing draws on kept-out material") was
  wrong for the same reason. Exclusions are now recorded by message id, and the read and the writer see neither
  screened-out lines nor generated titles and descriptions. A reject-on-any-dissent rule would add 12 exclusions in
  five weeks (8 in severe categories); not adopted, a narrower rule is proposed.
- Selection without absolute scores, on the five frozen weeks with synthetic and real controls: listwise choice
  rejects controls but picks a steady fraction of anything it sees; pairwise strengths against synthetic controls
  set the bar at the floor; a comparison in both orders with the admins' own example kept 2 to 6 a week and no
  control. `observer build` now makes the minimal layout by default with that rule (the admins' two W51 examples as
  references) and facts by interest, novelty and one per family; the old prose drafts are frozen as a baseline and
  W48 to W52 were rebuilt: 4, 0, 5, 3 and 7 conversations, 11, 4, 9, 7 and 9 cards, 91, 0, 95, 62 and 138 generated
  words. W49 has no conversation above the bar. The admins' first example is in W51; the second has no card, its
  observation failing the grounding checks.
- Synthetic claim verification: the local model without thinking caught all 43 perturbed claims (attribution,
  number, order, cause, first) with 1 false alarm in 43; with thinking it was more lenient about causes. Kept apart
  from human judgements.
- The model program proposals gain a revision for the two ranking problems (contextual retrieval, editorial
  preference), kept apart.
- Stage 1, second night pending; first night's coverage: 14,593 of 67,372 messages in the window (22 percent).

## 2026-12-30, afternoon: history rewrite and privacy checks, the dissent rule, small rerankers, discoveries

- Privacy: an audit of every reachable commit (the new deterministic check plus a local-model review of each added
  line) found private details in four commits unique to `analysis-core/production`, two of them from the
  2026-12-28 incident that the scrub had left in history. Those commits were rewritten with a lease, verified from a
  fresh clone (tip tree identical, other branches untouched); a recovery bundle is in private storage. Older
  commits shared with `master` were not rewritten; what to do with them is the admins' decision.
  Pre-commit and pre-push hooks now run `dev/privacy_check.py` (private lists built outside the repository, hashed
  phrases, findings shown without the matched text) and pre-push adds the local-model review. On the first day they
  caught two real figures and a host path in new code before commit.
- Screening: two sampled repeat screens per publishable candidate; a severe dissent excludes the candidate or its
  lines, editorial ones are flagged for review. In the rebuilt drafts that excluded 3 to 16 candidates and 25 to 39
  candidates' lines a week. An independent regression audit covers both leak mechanisms. Every earlier baseline and
  variant (90 issues) is marked contaminated.
- `/recall`: gte-multilingual-reranker-base over 100 candidates, without the large model, beats the deployed
  rerank on events (.33 against .26 found in the top 4) and who-and-when (.68 against .60), ties on gist (.85), and
  as the stage before the large model gives the best results measured (events .50, gist .95, who-and-when .78, both
  real queries first); 594 MB of GPU memory and 0.1 s per query, or 10 s on CPU. Qwen3-Reranker-0.6B costs more and
  is not better. Not deployed; a proposal.
- Discoveries: twelve families in `findings.py` over all 416,887 messages in about a minute, four of them checked
  against shuffled archives (habits 36 against 2 to 5 by chance, rituals 25 against 4 to 6, reaction habits 25
  against none). Spread is a negative result: calibrated against common words, one expression of 2,351 remains. A
  private browser page is in the bundle. The minimal layout offers the publishable families as candidates.
- Rebuilt W48 to W52 (the previous minimal drafts frozen as a baseline): 4, 2, 6, 5 and 1 conversations; 9, 8, 12,
  12 and 6 cards; 0, 2, 2, 3 and 3 discovery cards. Of the 19 conversations the previous drafts chose, 4 are still
  chosen, 7 lost the reference comparison on rerun, 4 had no usable observation this time, 3 fell to a severe
  dissent and 1 to the main screen. The reference rule is noisy from run to run (Jaccard 0.0 to 0.8 between a rerun
  and the drafts), and swapping a reference moves the choice about as much. Two reruns of the rule in one session agreed at
  Jaccard 0.0 to 0.4; averaging the answer probabilities over both orders is steady (0.70 to 0.91) but shows the
  model preferring most candidates to the references, so the rule's strictness is mostly noise. Unchanged until
  marks exist to calibrate a margin.
- The second W51 reference example failed a style check (no closing punctuation), not grounding; finish reasons are
  recorded now. Observations are grounded clause by clause: on 26 harder synthetic claims a whole-sentence check
  missed every false claim placed beside a true one, a clause check caught all four.
- Stage 1, night 2: 15,303 messages in 2 h 33 min; 29,884 of 67,372 in the window (44 percent). All five replies
  split across a lane cut are more than a day after their parent (5 of 9, against 1 of 35 elsewhere); none under a
  day. No references from drafts, baselines or the Chronicle point to a retired conversation. The vLLM load sampler
  recorded nothing during the nightly (the metrics port did not answer), so the busy threshold is still untested
  against real contention.

## 2026-12-31, the 2026 Wrapped special edition

The admins put the engineering milestones on hold for an annual retrospective, built from what already exists
and reviewed privately before anything is posted. [experiments/wrapped_2026](../experiments/wrapped_2026/README.md)
builds it on the GPU host in about forty seconds once screens are cached: statistics from the whole observation
archive (every day of 2026 is observed; the conversation graph is not relied on), about ten Discord-ready
messages with charts sized for a phone, and a self-contained review copy with the exact message texts, chart
downloads, an evidence section per card, coverage notes and a supplement.

All text is fixed captions filled in from computed values; the local model only screens. Every quoted message
and three uses of every expression shown go through the Observer's screen with their neighbours and the
severe-dissent rule; about a third of the candidates survive, and a card quotes only candidates whose every line
passed. The first vocabulary pass let through expressions the local model reads as ordinary words (misspellings,
elongations) and slang; the lore report's classifier now filters them: the server's own vocabulary is limited to
expressions the model does not recognise, and arrivals and departures exclude general and foreign words. Term
samples were first drawn in set order, so every run re-screened them; they are now seeded per expression from a
fixed window and a rerun screens nothing. Before midnight KST the edition calls itself provisional; the refresh
after the cutoff is the same command, which screens the year's last messages and adds the closing card.

Marks saved from the bundle's Discoveries page now import with `notes` (page "discoveries", kind "discovery"), and
each discovery run prunes marks on findings that no longer exist in the views.

## 2026-12-31, the docs as a product

The dated specs and plans (about 300 KB, including a foundation plan that had long been carried out) were folded
into topical docs, as in the owner's other repositories: architecture (design, settled decisions, and planned
work such as individual Wrapped), operations (the runbook without its history), evaluation (what was measured),
research (what was explored, what failed, what is open), with privacy, decisions and this devlog unchanged in
purpose. The README now describes what Panoptibot does for a server instead of its version and stage numbers. The
logo was redrawn as an SVG, tilted, with a dark variant. The removed files remain in git history.

## 2026-12-31, the old history rewritten

The private details left in commits from May to July 2026 (member names in test fixtures, a game name, a Discord
id) were replaced in every commit on every branch, and the whole history now passes the privacy check. Clones made
before this point still hold the old commits and should be replaced.

## 2026-12-31, private settings and training

The narrator's background on the server and the list of languages used to judge how rare a word is now come from
the GPU host's private env file instead of the code. The admins allowed training on derived labels, per model,
with weights kept on the GPU host and retrained on a schedule after deletions and opt-outs; nothing has been
trained yet.

## 2026-12-31, the 2026 Wrapped posted

A timer rebuilt the public edition at 21:50 KST from cached screens and posted its ten messages to the wrapped
channel at 22:00, pings off. Its figures say they run to 21:50 on 31 December, so nothing claims the full year.

## 2026-12-31, a small reranker in front of the large one

`/recall` now widens its candidates to 100 and has gte-multilingual-reranker order them on the GPU host's CPU,
before the local model marks the best 30 when it is free. With the model out, gte's order stands instead of the
search order, so most questions are reranked at any hour. Reading the passages one conversation at a time took
longer than gte itself; they are now read in one query.

## 2027-01-01, individual Wrapped review copies

Once 2026 ended, every member's latest week, December and 2026 were built with screened quotes and drawn in all
ten themes, for the admins to review privately. Members under the activity floor get the short quiet version. The
command, its table and the nightly step wait on that review.
