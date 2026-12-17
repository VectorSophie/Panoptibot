# Panoptibot 2.0, spec 2: analysis core

Status: specified 2026-12-17. The admins settled the open decisions of the
[roadmap](../plans/2026-12-16-analysis-core-roadmap.md) on 2026-12-17 (section 2). This spec covers the shared
conversation graph and its analytical infrastructure (roadmap phases 1 to 3) and the first feature built on it,
admin `/recall` (phase 4). Chronicle, Lore Evolution, Culture Atlas, Catch-up and the Weekly Observer each get their
own product design and review later. The spike's demonstrations of them are not ported into commands.

Inputs: [spec 1](2026-12-09-panoptibot-2-foundation-design.md) (storage, privacy gate, one enforcement point, roles),
the [disentanglement spike](../../../experiments/disentangle/README.md) (measurements, models, prompts) and the
roadmap (principles, inventory, phases). Where this spec and the roadmap differ, this spec governs.

## 1. What this builds

A nightly pipeline on the GPU host that turns the observations the foundation already stores into conversations:

- which messages belong together (membership), revisable and correctable;
- how conversations divide (subtopics) and relate (continuations, related topics, explicit replies across them);
- short titles and descriptions grounded in member messages;
- message vectors for semantic search;
- coherence audits that propose corrections to the admins.

Everything is stored as revisable analytical state in Postgres, and vectors go in Qdrant. Every row records the run that produced
it, and all of it follows the same deletion and opt-out rules as the messages it came from. The bot reads that state
for `/recall`.

Not in this spec: significance and relevance ranking (a separate future problem), the contextual neural ranker
experiment, the other five features, and any training on Discord content.

## 2. Decisions (admins, 2026-12-17, binding)

1. Analysis store: a dedicated `analysis` schema in the existing Postgres, written by a restricted role used by the
   GPU host. Canonical ingestion data stays protected: that role can read only the filtered views and can write only
   analysis tables.
2. Schedule: an initial historical backfill, incremental nightly processing, a rolling 30-day reconciliation, and
   targeted rebuilding when necessary.
3. Boundaries: membership is channel-local by default. A Discord thread is a separate source container and can hold
   several conversations. Relationships may cross channels, but membership never merges across them.
4. Reasons: keep structured evidence, provenance and uncertainty. Brief explanations are kept for debugging and
   corrections. Reasoning text beyond that is not kept, and thinking traces are never stored. Derived data follows the
   same deletion and opt-out rules as its sources.
5. Human evaluation: a blind labelling exercise of about 120 messages is prepared now. Labels are scored when they
   exist, and implementation does not wait for them.
6. Preserved from the spike:
   - Qwen4 for assignment and interpretation;
   - explicit reply edges as independent observations;
   - participant- and recency-based conversation memory;
   - Qwen3-Embedding for retrieval, semantic search and subtopics;
   - GLM-5.3 for independent coherence audits;
   - stable conversation ids, revisable membership, split and merge lineage, and persistent corrections;
   - no predetermined conversation length;
   - no neural reranker in assignment.

## 3. Layers

| layer | holds | written by | read by |
|---|---|---|---|
| Observations (`public`, spec 1) | messages, edits, deletions, replies, mentions, reactions, members | the bot (`panoptibot_app`) | analysis only through `v_messages`, `v_reactions`, `v_members` |
| Analysis (`analysis` schema) | runs, assignments, conversations, lineage, subtopics, relations, titles, audits, corrections | the GPU host (`panoptibot_analysis`); corrections also by the bot | the bot, the GPU host |
| Vectors (Qdrant, collection `pb_messages`) | one vector per message, payload ids only | the GPU host | the bot (`/recall`) |

Analysis never edits observations. Explicit replies are never copied into analysis: views join
`v_messages.reply_to_id` to the current assignments, so no membership change can remove a reply edge. Thread
starters are also read from observations: a Discord thread started from a message has that message's id as its
channel id.

## 4. Analysis store

### 4.1 Tables

All of these are in schema `analysis`, owned by `panoptibot_app` and created by migrations. Ids that refer to
messages are Discord message ids. No table holds message text.

- `runs`: one row per pipeline run.
  - Columns: `id`, `kind` (`nightly`, `backfill`, `rebuild`, `audit`), `status` (`running`, `ok`, `failed`),
    `started_at`, `finished_at`, `code_version` (git commit), `config` (models and revisions, serving, prompt
    hashes, parameters, seeds), `counts` (messages, calls, tokens, retries, skips) and `resources` (wall time, GPU
    time, peak memory).
  - `error` holds exception types and messages from the code, never message content.
- `containers`: one row per source container (a channel or a thread). It holds `assigned_through` (the newest
  message assigned in order), `backfill_complete` and `last_run_id`.
- `conversations`
  - Columns: `id` (a surrogate, stable; section 6.6), `container_id`, `status` (`active`, `retired`), `title`,
    `description`, `text_source_ids` (the member messages the text was generated from), `text_stale`,
    `coherent_by` (a correction that marks the conversation as checked), `audited_at`, `run_id`, `updated_at`.
  - Sizes, spans and participants are not stored. They are computed from assignments joined to `v_messages`, so
    they cannot go stale.
- `assignments`: one row per assigned message (`message_id` primary key).
  - Membership: `conversation_id` and `decision` (`join`, `new`, `ambient`).
  - Evidence: `evidence` (structured: candidate conversations shown, the explicit reply parent and where it sat,
    the memory candidates and which generator proposed each, retries). This holds ids and codes only.
  - Uncertainty: `flags` (codes such as `reply_elsewhere`, `schema_retry`, `audit_flagged`) and `uncertain`.
  - Other columns:
    - `reason`: the model's one-line explanation, capped at 160 characters, kept for 30 days (section 5.3);
    - `pinned_by`: the correction that fixed this membership, which the assigner never changes;
    - `stale`, `run_id`, `assigned_at`.
- `lineage`: `conversation_id`, `predecessor_id`, `kind` (`split`, `merge`, `rebuild`), `run_id` or
  `correction_id`, `at`. A retired conversation's successors are found here, so old references still resolve.
- `subtopics` and `subtopic_members`: a hierarchy inside one conversation.
  - `subtopics`: `id`, `conversation_id`, `level`, `parent_id`, `title`, `text_source_ids`, `text_stale`, `run_id`.
  - `subtopic_members`: `subtopic_id`, `message_id`.
  - Subtopic ids are not stable across recomputation. References use the conversation id and message ids.
- `relations`: `a_id`, `b_id` (conversations, any containers), `kind` (`candidate`, `continues`, `references`,
  `recurring_topic`, `similar`; migration 005), `score`,
  `evidence`, `origin` (`run`, `correction`), `run_id` or `correction_id`.
- `audits`: `conversation_id`, `run_id`, `model`, `verdict` (`coherent`, `over_merged`, `unclear`), `split_points`
  (message ids), `reason` (one line, same rules as assignment reasons), `created_at`.
- `corrections`: `id`, `op` (section 7), `args` (message ids and kinds, no text), `status` (`proposed`, `accepted`,
  `rejected`, `obsolete`), `origin` (`admin`, `audit`), `audit_id`, `author_id`, `created_at`, `decided_at`,
  `decided_by`.
- `vector_purge`: Qdrant points waiting to be deleted (`point_id`, `queued_at`), filled by the privacy triggers and
  drained by the bot.

Two views carry what observations already know:

- `reply_links`: every explicit reply between two assigned messages, with both conversation ids. A reply whose two
  messages sit in different conversations is a cross-conversation relation by definition.
- `thread_starts`: a thread container and the message it was started from, with that message's conversation.

### 4.2 Roles

- `panoptibot_analysis` (new, login, used by the GPU host over Tailscale):
  - `SELECT` on `v_messages`, `v_reactions`, `v_members`;
  - `SELECT, INSERT, UPDATE, DELETE` on the analysis tables except `corrections` (`SELECT, INSERT`: it proposes,
    it never decides) and `vector_purge` (no access);
  - `USAGE` on the analysis sequences, and `EXECUTE` on `analysis.apply_correction`.
  - No access to any other `public` table or view, including `heartbeat`. It cannot create, alter, drop, truncate or own
    anything.
  - Like `ensure_ml_role`, `ensure_analysis_role` re-applies these grants on every `panoptibot-init-db`, so tables
    added by later migrations are covered. A test enumerates the role's effective privileges.
- `panoptibot_ml` (spec 1, read-only) gets nothing in `analysis`. The watchdog sees the pipeline through the
  `analysis` heartbeat row (section 4.3).
- `panoptibot_app` owns everything and runs migrations, the privacy triggers, `/recall` reads and admin corrections.

### 4.3 Guards in the database

The guards live in Postgres, where neither role's code can bypass them.

- Insert guard. A `BEFORE INSERT` trigger on `assignments` and `subtopic_members` locks the source message row
  (`FOR SHARE`) and skips the row if the message is not visible in `v_messages`. A `BEFORE INSERT OR UPDATE` trigger on
  `conversations` and `subtopics` does the same for `text_source_ids`: if any source message is no longer visible,
  the text is stored as `NULL` and `text_stale` is set. The lock makes this exact. A deletion either commits first
  (the guard sees it and skips) or waits for the analysis write to commit, after which its trigger removes what was
  written. A message deleted while the nightly job was computing therefore never lands in the analysis.
- The trigger functions are `SECURITY DEFINER`, owned by `panoptibot_app`, with a pinned `search_path`. Neither
  role can call them directly.
- Runs report health through a trigger: when a run finishes `ok`, a `SECURITY DEFINER` trigger upserts the
  `heartbeat` row `analysis` with the run id, kind and counts. This way the writer role never needs access to
  `heartbeat`.

## 5. Privacy propagation

Derived content is content (roadmap principle 4). Generated titles, descriptions, reasons and vectors may restate
any message their model saw, so the rules below err towards removal.

### 5.1 Triggers on observations

Statement-level triggers on `public.messages`, using transition tables, call `analysis.forget(ids, keep_membership)`
in the same transaction as the change.

| change in `messages` | covers | effect |
|---|---|---|
| `content_state` leaves `stored` (deleted, withheld) | delete events, verify sweeps, channel deletion, opt-out (which withholds every message by the author) | forget, membership removed |
| row deleted | channels leaving scope (`apply_channel_scope` deletes their messages) | forget, membership removed |
| stored `content` changes | edits | forget, membership kept and marked `stale` |

`forget` does the following, in set-based SQL:

1. In every conversation containing a forgotten message:
   - set `title`, `description` and the subtopic titles to `NULL` and mark them `text_stale`;
   - set the `reason` of every assignment and audit in that conversation to `NULL`, because a reason can restate a
     neighbouring message.
2. Delete the message's `assignments` and `subtopic_members` rows (not for edits).
3. Queue the message's vector in `vector_purge`.

Message ids that stay in `evidence`, `split_points`, `lineage` and `corrections` are metadata, just as the tombstone
row in `messages` is. They carry no text.

A test reads the catalog and fails if an analysis table has a message-id column that `forget` does not handle, so a
later migration cannot add derived data that escapes these rules.

### 5.2 Vectors

The bot drains `vector_purge` every 5 minutes. It deletes the points from Qdrant and then the queue rows, and it
retries while Qdrant is down. A missing collection counts as already deleted. The nightly job has two backstops:

- After writing vectors, it re-checks those ids against `v_messages` and deletes any that left.
- Each night it deletes every point in `pb_messages` whose id is no longer in `v_messages`.

Point payloads hold container, conversation and time only, no text and no author.

### 5.3 Timing and retention

- Deleted messages, withheld messages, opt-outs and scope changes reach analysis rows in the same transaction that
  purges the message text. They reach Qdrant within one drain cycle, which stays inside what the privacy page
  promises for the messages themselves.
- An edit nulls generated text and marks the derived data stale immediately. The next nightly run regenerates it.
- Assignment and audit reasons are set to `NULL` once they are 30 days old. Structured evidence and flags remain.
- The job never stores thinking text, and it never logs message text, titles or reasons. Its logs and `runs` rows
  hold counts and ids only.
- `/privacy show` and `docs/privacy.md` say that conversations, titles and search vectors are derived from messages
  and removed with them.

## 6. Conversation graph pipeline (GPU host)

The pipeline is runtime code in `panoptibot/analysis/`, run as `panoptibot-analysis` on the GPU host. It connects as
`panoptibot_analysis`, calls the local LLMs through llama-swap, runs the embedding model in-process, and goes through
gpuq so it does not disrupt other workloads. Its GPU dependencies are an optional extra (`analysis`), so the bot
image stays small.

### 6.1 Containers and order

Each `v_messages.channel_id` is a container, and a thread is its own container. Messages in a container are
assigned in id (time) order. Containers are independent and processed concurrently, with a configurable LLM
concurrency (3 to 5 in the spike). A conversation never spans two containers. Relations can.

### 6.2 Assignment (Qwen4)

For each target message, the job promotes the spike's DLA+SC assigner (`llm_dla.py`), rewritten with tests:

- Recent window:
  - the 40 previous messages of the container, already assigned, and 5 subsequent messages shown for reference only;
  - candidate dialogues are the conversations with a member in the window, each shown with up to its last 30
    messages.
- Earlier dialogues come from conversation memory (section 6.3). They are rendered the same way as recent dialogues
  (up to 30 messages, the explicit reply parent included), and the wording is neutral. The oracle diagnosis showed
  this rendering and wording beat the as-run prompt (IRC 30 to 36 of 50).
- Messages carry their explicit reply target and mentions, as in the spike. The reply is evidence for the model. It
  does not force membership.
- Model: Qwen4-35B-A3B FP8 (`Qwen/Qwen4-35B-A3B-FP8`, revision 7e689cc8), served as in the spike's configuration of
  record, with thinking on, temperature 0, and the spike's JSON schema (`is_new_dialogue`, `dialogue_id`, `reason`;
  the reason is cut to 160 characters). Thinking content is discarded on receipt. Utterances are numbered locally
  within each prompt rather than by message id.
- Ambient: a self-linked message that is very short, reaction-like or attachment-only gets `decision = ambient`.
  The rule is the spike's.
- Flags:
  - `reply_elsewhere` when the explicit reply parent ends up in another conversation; that pair then appears in
    `reply_links` as a cross-conversation relation;
  - `schema_retry` when the response needed a retry;
  - `uncertain` when any flag is set.
  - No confidence score is invented. A calibrated one can be added later if it is measured on IRC dev.
- Pinned assignments (from corrections) are shown as context and never changed.
- Writes: one assignment per transaction, together with the container cursor (amended during implementation from
  batches of 50: the LLM call per message dominates the cost, so per-message commits cost nothing measurable and a
  crash loses at most one decision). The `FOR SHARE` locks of the insert guard are held only briefly.

### 6.3 Conversation memory

The roadmap's memory, with the two simple generators only:

- participant: conversations in the same container, active in the last 7 days and not in the recent window, in
  which the target's author took part, most recent participation first;
- recency: the same set, most recently active first.

Default candidates are the top 1 from each generator, deduplicated, plus the conversation of the explicit reply
parent when that parent is outside the window. On IRC, assignment was best with the fewest candidates (top 1: 33 of
50, top 3: 29). On Discord the pool size did not change the outcome. The counts are parameters recorded in each
run, and the IRC regression gate (section 9) measures the default. The learned combination is not used.

### 6.4 Embeddings, subtopics, relations

- Embeddings: Qwen3-Embedding-4B (revision 5cf2132a, bf16, transformers) for every message that is new or
  re-embedded because of an edit. The input is the message text, as a document without an instruction. A message
  needs a vector when it is assigned and has no point, so an edit (which queues a purge) is re-embedded on its own.
  Subtopics and relations re-embed member messages in memory in the spike's format (instructed, `name: text`), so
  the spike's thresholds carry over and no conversation-level vector is stored that could outlive its messages. Vectors go to `pb_messages`. If memory is tight,
  Qwen3-Embedding-0.6B (tied with 4B in the spike) is the configured fallback, and the run records which model it
  used.
- Subtopics are computed for conversations of 12 or more messages whose membership changed. The method is
  multi-resolution Leiden (CPM, resolutions 0.02, 0.08, 0.2, `seed=0`) over explicit reply edges plus
  within-conversation semantic kNN edges, as in `graph.py`, with its parameters carried over under regression tests.
- Relations (revised 2026-12-17 at the admins' request, after 27 of 30 relations in the first live window came out
  as `continues`):
  - shared participants within a week, similarity above the spike's cut (mean member vectors) and explicit
    cross-conversation replies only nominate candidates, at most three per conversation (replies always);
  - Qwen4 judges each candidate from excerpts of both sides: `continues` (resumes the same discussion),
    `references` (points back to something specific but is about something else), `recurring_topic` (the same
    subject, independently) or none. A typed relation needs cited messages on both sides;
  - otherwise a pair above the similarity cut is kept as `similar` (similarity without an established
    relationship) and anything else is dropped, so a conversation may have no relations;
  - explicit cross-conversation replies stay observations in `reply_links`;
  - within a container and across containers. Topical similarity never creates membership.

### 6.5 Titles and descriptions (Qwen4)

Titles and descriptions are generated for conversations and subtopics whose membership changed or whose text is
stale. They use `titles.py`'s prompts and grounding check: a description that does not cite member messages is
dropped. The member messages shown to the model are stored in `text_source_ids`, which is what the insert guard and
`forget` key on.

### 6.6 Identity, lineage and rebuilds

- In incremental runs, ids are naturally stable. A message either joins an existing conversation or starts a new one
  with a new id.
- A rebuild reassigns a range of a container from scratch, for example after a model or prompt change, when an audit
  shows a systematic problem, or at the backfill seam. Each new cluster then inherits the id of the old conversation
  it overlaps most, if they share more than half of either. Ties are resolved by greatest overlap, and each old id is
  inherited at most once.
- Unmatched clusters get new ids. Old conversations that pass their id on to no cluster are retired, with `lineage`
  rows to the clusters that took their members.
- Accepted corrections are reapplied after every run and rebuild (section 7).

### 6.7 Schedule

A systemd user timer on the GPU host starts the nightly run at 04:00 server time through gpuq (one GPU). Each run,
in order:

1. Reconcile the last 30 days:
   - assign messages that are visible but have no assignment, such as late arrivals from the reconciler's catch-up;
   - reassign stale (edited) assignments in context, as targeted single-message updates.
2. Assign new messages after each container's cursor.
3. Embed new and stale messages, then run the Qdrant backstops.
4. Recompute subtopics, relations and titles for touched conversations, and regenerate stale text anywhere.
5. Reapply accepted corrections, null reasons older than 30 days, finish the run, and unload the models it loaded.

Implementation notes (amended 2026-12-17):

- `nightly` processes only containers that a backfill has started. Before the first backfill it assigns nothing, so
  the timer can run safely while the pipeline is validated on bounded windows. Containers created after the
  backfill began start on their own at their first message.
- Steps 3 and 4 work from `conversations.text_stale`, which every membership change, edit and deletion sets and
  which titles clear. Work a run did not finish carries over.
- The GPU steps (embeddings, subtopics, relations) run as a separate gpuq job (`GPU_RUN`, one GPU), so no GPU is
  held while the LLM assigns. LLM calls go through llama-swap, whose models reserve their own GPU through gpuq. A
  run unloads a model only if it loaded it. The point sweep needs no GPU and runs every night.
- Every run records its configuration in `runs.config` (model and revision, prompt hash, window, memory and
  budget) and its counts and resources (LLM calls, tokens, retries, decisions and flags, vectors, subtopics,
  relations, titles, wall and GPU time, peak GPU memory) in `runs.counts` and `runs.resources`.

Other runs:

- Backfill (once, resumable): `panoptibot-analysis backfill --budget <hours>`, run nightly after the incremental run
  until every container is complete.
  - Phase A covers the last 30 days, starting cold, so `/recall` becomes useful early.
  - Phase B covers older history, oldest first.
  - When phase B reaches the start of phase A, a targeted rebuild of phase A's first 200 messages per container joins
    conversations that cross the seam.
  - Cursors make it safe to interrupt.
- Rebuild (on demand): `panoptibot-analysis rebuild --container <id> --since <date>`.
- Audit (weekly, two GPUs through gpuq, GLM-5.3-Flash NVFP4 as in the spike's configuration of record):
  - covers conversations of 150 or more messages that are new, or have grown by a quarter, since their last audit;
  - uses `judge.py`'s prompts;
  - an `over_merged` verdict writes a `proposed` split correction with its split points;
  - nothing is applied automatically.
  - 150 is the roadmap's operational starting point, not a definition of coherence.
  - Added 2026-12-17: the audit also judges same-channel `continues` pairs less than six hours apart with the
    same prompt; one continuing exchange writes a `proposed` merge. It runs inside a two-GPU gpuq job.
- Corrections are reapplied at the end of every run (`analysis.reapply_corrections`).

Costs are measured on the first runs and recorded in `runs.resources`. The spike's estimate was about 18 minutes
of one GPU for the busiest day's main channel, but production numbers replace it.

### 6.8 Failure

A failed run records `status = failed` with the error type, and it leaves committed batches and cursors in place, so
the next run continues. LLM calls retry with backoff on rate limits and connection errors, as in the spike. The
bot never waits on the pipeline. Features show "not available yet" for containers that have not been processed.

## 7. Corrections and invalidation

The operations work on message ids, so they survive reruns and rebuilds:

| op | args | effect |
|---|---|---|
| `merge` | one message in each of two conversations | the later-starting conversation is retired into the earlier one |
| `split` | a conversation (by a member message) and the messages that leave it | the leaving messages form a new conversation |
| `move` | messages and a member of the target conversation | the messages change conversation |
| `relate` / `unrelate` | two member messages and a kind | adds or suppresses a relation |
| `keep` | a member message | marks the conversation as checked (`coherent_by`), which suppresses audit proposals until it grows by a quarter |

- One SQL function, `analysis.apply_correction(id)`, applies an operation for both the bot (when an admin accepts)
  and the job (reapplying after runs).
  - It pins the affected assignments (`pinned_by`), writes `lineage`, and marks the text of touched conversations
    stale.
  - A correction whose messages have all been forgotten becomes `obsolete`.
- Admins act through an admin-only `/corrections` command in the admin channel:
  - `list` shows pending proposals as cards with jump links;
  - `accept` and `reject` decide proposals;
  - `merge`, `split` and `move` create direct corrections.
- Invalidation:
  - edits mark derived data stale (section 5.1);
  - the nightly reconciliation handles the last 30 days;
  - beyond 30 days an edit is re-embedded and its conversation's text regenerated, but its membership is kept until
    a rebuild.

## 8. Admin `/recall`

The first usable feature. It is admin-only and available in the admin channel, as decided for spec 2a.

- Input: a query, and optionally a granularity (`conversation`, the default, or `subtopic`), a channel and a date
  range.
- Search:
  1. The query is embedded by the same model on the GPU host. The bot sends the query over Tailscale to an
     embedding endpoint the GPU host serves, which is the decided dependency on the GPU host.
     As implemented (2026-12-17): the endpoint runs on the GPU host's CPU (one short query at a time, loaded on
     demand), so it never holds a GPU outside gpuq. It listens on loopback, and the bot reaches it through an SSH
     sidecar container, because the tailnet allows only SSH from the bot host to the GPU host.
  2. Qdrant returns the nearest messages, filtered by channel and time.
  3. Hits are grouped by conversation or subtopic. A group's score is its best member similarity, and ties go to
     more matching members.
- A result card shows:
  - the title (or "untitled" while the text is stale), the channel, the date span, the size and the number of
    participants;
  - up to three cited messages, each quoted with its neighbours inside the same conversation;
  - a jump link for each quote and one to the conversation's first message.
- Quotes are read live from `v_messages` when the card is built, so anything deleted or withheld since indexing never
  appears. Cards are ephemeral. Cross-conversation replies and `continues` relations are listed as links to the
  related conversations.
- When the GPU host or Qdrant is down, `/recall` says so. There is no lexical fallback.
- Ranking by significance is not part of `/recall`. Results are ordered by similarity only.

## 9. Evaluation and testing

- Database tests run against a scratch Postgres (`TEST_DATABASE_URL`, never production), following spec 1:
  - role privileges;
  - every privacy path in section 5, including the insert-guard race with two connections;
  - the catalog coverage check;
  - correction application and survival across a rebuild;
  - the run heartbeat.
- Pipeline units ported from the spike get regression tests on synthetic inputs, labelled as such: prompt rendering,
  memory ranking, ambient rules, id matching and lineage, Leiden with a fixed seed, and grounding checks.
- Gates for stage 2, run from `experiments/`, which may import runtime code:
  - IRC regression (mandatory): exact-match F1 of at least 55.6. This is the spike's reference minus one point.
    - Metric: the F1 of predicted conversations that exactly equal a gold conversation, with singleton
      conversations excluded on both sides. It is pooled over the 10 files and 5,000 annotated messages of the
      Ubuntu IRC test set (Kummerfeld et al. 2019) and computed by `exact_match` in
      `experiments/disentangle/metrics.py`, which matched the official DSTC8 scorer on the spike's predictions.
    - Reference: 56.6 (P 55.1, R 58.3), from Qwen4-35B-A3B DLA+SC with thinking, a plain 40-message window and no
      retrieval.
    - The production configuration, with its conversation memory, must reach the threshold on its own. The
      plain-window figure is reported alongside it.
  - Explicit reply edges (mandatory): every explicit reply whose two messages are both visible and assigned appears
    in `reply_links`. This holds by construction, because edges are read from observations, and the gate checks it
    by query anyway.
    - Reply preservation and membership are separate properties: a reply's two messages need not belong to the same
      conversation.
    - The share of replies whose endpoints share a conversation is a comparative diagnostic against the spike's Qwen4
      thinking run on sample3 (316 of 324). It is reported, not gated, and so is ARI against the spike's partitions,
      because greedy decoding under vLLM batching is not reproducible.
  - Bounded samples first: the pipeline runs end to end on the pinned natural samples and on one bounded window of
    live data before any unrestricted historical backfill starts.
  - Measured nightly cost.
- Blind labels: the exercise prepared now has two stretches of 60 target messages each, with 30 messages of context:
  - sample1, inside the region where the dominant long conversation is in question;
  - sample3, a seeded random stretch.
  - Labelling uses `annotate.py --mode blind`, by one or two admins independently, and the stretch choice uses counts
    only.
  - When labels exist, the spike's runs and the production pipeline are scored on them with `metrics.py`. Results go
    in the experiment README (counts and metrics only) and examples go in the private report.
- Until the blind labels have been collected and scored, the pipeline is described as validated on IRC only. It
  is never presented as validated on this server's chat.
- `/recall`: the stage 4 exit is that the admins use it on real questions. Their reported misses go to the corrections
  backlog or the evaluation notes.

## 10. Operations

- `panoptibot-init-db` applies the analysis migrations, sets up `panoptibot_analysis` when `ANALYSIS_DB_PASSWORD` is
  set, and refreshes the grants of both GPU-host roles.
- GPU host environment: `ANALYSIS_DATABASE_URL`, `QDRANT_URL`, `QDRANT_API_KEY`, `LLM_ENDPOINT` (llama-swap) and the
  lab-independent model settings. Real values live in a gitignored env file, as for the watchdog.
- `panoptibot-analysis check` verifies, from the GPU host, that its role can read the views and write the analysis
  tables, cannot read raw tables, and reaches Qdrant and the LLM endpoint.
- Health:
  - `/health` shows the `analysis` heartbeat and the length of the vector purge queue;
  - the watchdog alerts when the analysis heartbeat is older than 26 hours, once it has ever been seen, so nothing
    alerts before the pipeline is deployed.
- Backups: the nightly `pg_dump` includes the `analysis` schema. Qdrant is not backed up, because it is rebuilt from
  `v_messages`.

## 11. Code layout

- `panoptibot/analysis/`: runtime analysis code.
  - Stage 1 adds the store (runs, cursors) and the vector purge drain used by the bot.
  - Later stages add the assigner, memory, embedding, assembly, subtopics, titles, audit, corrections and pipeline
    modules.
  - Prompts are versioned files under it, and their hashes go into `runs.config`.
- `scripts/analysis.py` provides the `panoptibot-analysis` entry point.
- `panoptibot/commands/recall.py` and `panoptibot/commands/corrections.py`: admin commands, following the repository's
  command rules.
- `experiments/disentangle/` stays as it is: the regression harness, the labelling tool and the private report. Runtime
  code never imports it. Promoting spike code means rewriting it here with tests.

## 12. Stages and exits

1. Store, migrations, permissions, privacy propagation.
   - Exit: in tests, an empty pipeline run is recorded and beats; deleting a message, withholding it (opt-out),
     removing its channel from scope and editing it each remove or invalidate its derived rows and queue its vector;
     the insert guard holds under the race; the roles have exactly the privileges in section 4.2.
2. Conversation graph pipeline and nightly execution.
   - Exit: the section 9 gates pass, the nightly run is deployed on the GPU host through gpuq, its cost is measured,
     and the backfill has started.
3. Corrections, incremental updates and derived-data invalidation.
   - Exit: an accepted correction survives a rerun and a rebuild, and the observation it touched is unchanged; edits
     and late arrivals within 30 days are reassigned.
4. Admin `/recall`.
   - Exit: the admins use it on real questions.

Each stage updates the README status table, `docs/DEVLOG.md`, `docs/architecture.md` and, where behaviour changes,
`docs/privacy.md`.
