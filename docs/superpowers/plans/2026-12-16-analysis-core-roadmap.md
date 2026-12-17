# Panoptibot 2.0 analysis core: roadmap

Status: accepted 2026-12-17. The admins' answers to section 6 and the binding design are in
[spec 2](../specs/2026-12-17-panoptibot-2-analysis-core-design.md), which governs where the two differ. Written
2026-12-16, before that spec,
and it turns the [disentanglement spike](../../../experiments/disentangle/README.md) into an order of work. Inputs:
[spec 1, section 11](../specs/2026-12-09-panoptibot-2-foundation-design.md#11-carried-into-spec-2-decided-2026-12-09-binding-input),
the spike's results and architecture recommendation, and the decisions taken on reviewing them (below).

The order is fixed by one rule: the shared conversation graph and its analytical infrastructure come first, and
the six user-facing features are built on top of it one at a time, each after its product design is reviewed.

## 1. Decisions this roadmap starts from

- Conversations are the base unit. Qwen4-35B-A3B (DLA+SC, thinking) assigns messages to conversations; it is the
  only component that recovers links nobody marked as replies.
- Explicit reply edges are observations, kept independently of conversation membership. A reply between two
  conversations does not merge them, and distance alone does not turn it into a `continues` relation; how the two
  relate is decided from evidence and stays revisable, while the edge itself is never dropped.
- Historical candidates come from conversation-level memory: conversations active in the last 7 days ranked by
  participation and recency, top 1 to 3, presented as earlier dialogues.
- Removed from the assignment path: Qwen3-Reranker-8B (chance level on this server's chat), the IRC-trained
  candidate ranker (does not transfer), message-level semantic retrieval as the main memory mechanism, and
  splitting conversations to enforce a size.
- Qwen3-Embedding stays, for search, semantic navigation, subtopics and relations.
- Conversation membership and hierarchy are revisable analytical state. Over-merges and fragmentation can be
  corrected later without losing what was observed.
- The coherence audit's 150-message threshold is an operational starting point, not a definition of coherence.
- The contextual neural ranker from spec 1, section 11 remains a separate future experiment, for content
  significance and contextual relevance (Catch-up, Chronicle selection). It is not part of conversation assignment.
- Product designs for the six features are not final until the admins have reviewed the private report.

## 2. Principles

1. Observations and analysis are separate layers. Observations are what Discord recorded and the foundation already
   stores: messages, edits, deletions, explicit replies, mentions, reactions, members, all read through the `v_*`
   views. Analysis is everything inferred: embeddings, membership, conversations, subtopics, relations, titles,
   audits. Analysis never edits observations, and any analysis can be rebuilt from observations plus recorded
   corrections.
2. Every analytical record names the run that produced it (code version, model revisions, prompts, parameters),
   so results can be compared across runs and reproduced. This follows the spike's record-keeping.
3. Corrections are first-class. A correction (merge, split, move a message, detach a subtopic, relate two
   conversations) is stored as an operation on message ids, applied on top of the latest run, and survives reruns.
   Audits propose corrections; admins accept them. Nothing is split automatically.
4. Derived content follows the source. Titles, descriptions, captions, LLM reasons and vectors are content. When a
   message is deleted or its author opts out, everything derived from it is removed or marked stale and regenerated,
   within the same time limits the privacy page promises for the messages themselves.
5. The GPU host computes, Postgres stores, Qdrant indexes, the bot reads. Heavy work runs as a nightly batch on the
   GPU host through gpuq and llama-swap; the bot never waits on it and degrades to "not available yet".
6. Runtime code never imports `experiments/`. Promoting spike code means rewriting it into `panoptibot/` with tests,
   not copying it. Experiments may import runtime code, which is how the IRC regression check reuses the production
   assigner.
7. No training on Discord content without explicit authorization. Calibration and training use authorized benchmark
   data; Discord content is used for inference and evaluation only.

## 3. Inventory

### Already implemented (foundation, on `master`, deployed)

| area | what exists |
|---|---|
| Ingestion | Live handlers, reconciler (backfill, catch-up, edit and delete verification), idempotent store |
| Observations | `messages` with `reply_to_id` and `mention_ids`, `reactions`, `members`, `channels`; filtered views `v_messages`, `v_reactions`, `v_members` |
| Privacy | `scope.toml` policy and gate, content CHECK constraint, opt-out, out-of-scope purge |
| Access | `panoptibot_ml` read-only role for the GPU host (views and `heartbeat` only), Tailscale |
| Vectors | Qdrant in Compose, health-checked, unused |
| Operations | Heartbeats, watchdog on the GPU host, nightly backups mirrored there, `/health`, doctor |
| Bot surface | Command registration and access gates, `/privacy`, `/help`, `/health` |

### Can be promoted from the spike

| spike code | becomes | notes |
|---|---|---|
| `llm_dla.py` prompt and assignment loop | incremental conversation assigner | per channel, carrying dialogue state between nightly runs instead of fixed windows; earlier dialogues from the conversation memory below |
| `convmem.py` participant and recency generators | conversation memory | the two simple generators only, no learned combination |
| `graph.py` conversation assembly | conversation builder | members, bridge messages, sessions, contiguity; explicit replies read from observations, not enforced into membership |
| `graph.py` subtopics and relations | hierarchy | Leiden CPM at 0.02, 0.08, 0.2; `continues` and `related_topic` as revisable relations |
| `encode.py` | embedding job | Qwen3-Embedding-4B (0.6B as the cheap fallback), vectors into Qdrant |
| `titles.py` | titles and descriptions | with its grounding check (every description cites member messages) |
| `judge.py` | coherence audit | proposes split points as corrections for admins; Qwen4 nightly, GLM-5.3 periodically |
| `features.py` Lore statistics | Lore Evolution core | weighted log-odds with an informative Dirichlet prior, already self-checked |
| `metrics.py`, IRC loaders | regression harness, stays in `experiments/` | runs the production assigner on the IRC test set; EM F1 must stay within a point of the spike |
| `annotate.py` | stays an experiment tool | blind labels remain the only Discord ground truth |

Not promoted: `linkmodel.py` (ranker and reranker edges), `retrieval.py` (message-level retrieval), the learned
memory combination, `oracle.py`, `pick_windows.py`, `report.py` (stays the private review tool), and the six feature
prototypes in `features.py` beyond the Lore statistics. The prototypes are for review; their product designs come
later.

### Needs to be built

- An analytical store: an `analysis` schema in the same Postgres, written by a new GPU-host role that can read the
  views and write only that schema. Migrations, role setup and doctor checks follow the foundation's pattern.
- Run orchestration on the GPU host: a nightly job that reads new observations since the last watermark, runs
  embedding, assignment, assembly, hierarchy, titles and audit in order, records the run, and is safe to rerun.
- Purge propagation on the bot host: when a message is deleted or a member opts out, delete its vectors and
  analytical rows, and mark conversations whose titles or descriptions drew on it as stale.
- Corrections: the operation records, their application on top of a run, and an admin-only way to accept audit
  proposals (a command or the private review page).
- Analysis health: a heartbeat for the nightly run, run status in `/health`, and the watchdog alerting on a missed
  run.
- Evaluation gates: the IRC regression check, a comparison against the spike on the three natural samples, and a
  small set of blind labels from the admins, before any feature reads the graph.

## 4. Analytical state, in outline

The spec will settle names and columns; the shape is:

- `runs`: one row per pipeline run (code version, model revisions, prompt hashes, parameters, status, cost).
- Per-run outputs, append-only: assignments (message, conversation, decision, model, reason), inferred links,
  conversations, subtopic groups, relations, titles and descriptions, audit verdicts.
- `corrections`: operations on message ids with author, time and status.
- Current state, materialized: the latest successful run with accepted corrections applied. This is what the bot and
  the features read. It can be rebuilt at any time from runs and corrections.
- Explicit reply edges are not copied: they are read from `v_messages.reply_to_id` and joined to the current state,
  so membership changes can never remove them.
- Conversation identity: a conversation is identified by its earliest member message, so ids stay stable across
  reruns that do not change its start, and corrections refer to message ids, never to run-local ids.

Older runs are kept for comparison for a bounded number of runs, and are purged like everything else when their
source messages go.

## 5. Phases

Each phase ends with a check that has to pass before the next starts.

0. Review and specification (now). The admins review the private report and the six feature demonstrations. Spec 2
   is written for the analysis core only (sections 2 to 4 of this roadmap), followed by its implementation plan.
   Exit: spec and plan approved.
1. Analytical store and plumbing. Schema and migrations, the writer role, run records, purge propagation, analysis
   heartbeat, doctor checks. Tests against a scratch Postgres, never production. Exit: an empty pipeline run is
   recorded; deleting a message and opting out a member remove its derived rows and vectors in tests.
2. Conversation graph pipeline. Embedding into Qdrant, incremental assignment with conversation memory, assembly,
   hierarchy, titles, audit, as a nightly batch over the 30-day analysis window, then once over the full history.
   Exit (as amended in spec 2, section 9): IRC exact-match F1 within a point of the spike's 56.6; every explicit reply
   edge preserved, with membership agreement reported as a diagnostic; bounded samples before any backfill;
   measured nightly cost. Blind labels are scored when available; until then nothing is described as validated on
   this server's chat.
   Status 2026-12-17: implemented on `analysis-core/production` except the weekly GLM audit, which writes proposed
   corrections and is built with phase 3. IRC gate passed (exact-match F1 59.5). One bounded live window passed
   (686 messages of one channel, every explicit reply in `reply_links`). The full backfill has not started.
   Later the same day: the audit was built with phase 3, a second window passed (1,302 messages of a slower
   channel), and the nightly run processes every channel's last 30 days; the older archive waits for the admins.
3. Corrections and review. Correction operations and their application; admin acceptance of audit proposals; the
   private review page reading the production graph. Exit: an accepted correction survives a rerun, and the
   observation it touched is unchanged.
   Status 2026-12-17: deployed. Corrections (merge, split, move, relate, unrelate, keep) are reapplied by every run;
   the weekly GLM audit writes proposals only and has not run yet (no conversation has reached 150 messages, and
   GLM needs both GPUs, which other users' unmanaged jobs hold). The private report reads the production graph.
   Relations were reworked first, at the admins' request: candidates are judged and must cite both sides.
4. First feature: Recall (admin `/recall`, as decided for spec 2a). It exercises search, reply edges and the
   hierarchy, and needs no generated prose. Exit: the admins use it on real questions.
   Status 2026-12-17: deployed for admins, over the last 30 days as the nightly runs cover them (the older archive
   comes after the admins have used it). Exit not yet met.
5. Further features, one at a time, each with its own product design after the review: Chronicle, Lore Evolution
   and Culture Atlas (spec 2), then the Weekly Observer and Catch-up (spec 3). Catch-up stays off until a ranking
   model passes the evaluation gate, as spec 1 requires.

Separate track, not scheduled: the contextual neural ranker experiment for significance and relevance, in
`experiments/`, trained only on authorized data.

## 6. Open decisions for the admins

1. Writer access: an `analysis` schema written by a new GPU-host role (recommended), or results shipped to the bot
   host and written there.
2. Coverage: nightly over the 30-day analysis window with a one-off full-history run (recommended), or full history
   on every run.
3. Channels and threads: conversations within a channel (what the spike measured), or across channels as well.
   Threads already inherit their parent channel's scope; whether a thread is always its own conversation needs a
   decision.
4. Stored reasons: keep the LLM's one-line reasons for each assignment (useful for audits and review; they are
   derived content and purged with their message), or keep only the decisions.
5. Blind labels: how much time the admins can give to labelling a stretch of each natural sample blind, with
   `annotate.py --mode blind`.
