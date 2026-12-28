# Historical expansion: a staged plan (2026-12-28)

Status: proposed, not started. The unrestricted archive run stays off until this plan is approved. All numbers
below are measured from production run records (`analysis.runs` 1 to 17), table sizes and the message store on
2026-12-28, unless marked as an estimate.

## 1. Where things stand

- In scope: 415,250 visible messages from October 2025 to December 2026 in 166 channels and threads.
- In the conversation graph: 36,633 (8.8%), almost all from 28 November 2026 onward (the 30-day window), plus
  everything new since. Unprocessed: 378,617.
- Unprocessed by month (thousands): 2025-10 3.2, 11 17.9, 12 36.6; 2026-01 28.2, 02 24.2, 03 26.9, 04 25.3,
  05 23.9, 06 26.1, 07 32.8, 08 35.8, 09 28.0, 10 43.2, 11 26.3 (of 36.8).
- One channel holds 188,799 of the unprocessed messages (50%); the next four hold 35,294, 29,974, 14,620 and
  12,631; 160 channels and threads have any.

## 2. Measured behaviour

| measure | value | source |
|---|---|---|
| backfill throughput, GPU free | 2,290 to 2,550 messages per wall hour | runs 4, 9, 10, 12 |
| backfill throughput, contended | 430 to 1,270 per hour | runs 5, 6, 7 (endpoint shared, derive waiting in gpuq) |
| LLM latency per call | 1.9 to 3.0 s (7.8 s under contention) | llm_seconds / calls |
| LLM work per message | about 1.1 calls, 6,900 prompt and 280 completion tokens | runs 9, 10 |
| derive (embeddings, subtopics) | about 0.055 GPU-seconds per message, peak 13 GiB | derive_seconds |
| nightly incremental | 960 to 1,000 messages, 19 to 27 minutes, about 1,100 calls | runs 13 to 17 |
| analysis tables | 38 MB for 36,633 messages (about 1.0 KB each) | pg_total_relation_size |
| Qdrant | 437 MB for about 36,600 vectors (about 12 KB each) | storage directory |
| bot host disk | 19 GB free of 233 GB (92% used) | df |
| GPU host /data | 470 GB free | df |

Assignment within one channel is sequential (each message is decided with the state of the messages before it),
so a channel advances at one LLM call at a time: about 1,200 to 1,900 messages per hour. Different channels run in
parallel, eight at a time (`CONTAINER_CONCURRENCY`).

## 3. What the whole archive would cost (estimates from the measurements above)

- Wall time: at the measured 2,300 to 2,550 messages per hour with all channels in parallel, 150 to 165 hours.
  The largest channel alone needs 188,799 / (1,200 to 1,900) = 100 to 160 hours, so it is close to the critical
  path; under contention both grow (runs 5 to 7 ran at a half or less).
- At the current nightly budget (3 hours, of which the incremental run takes about 25 minutes): about 60 to 100
  nights, the sum of the stages below. Weekend budgets of 8 hours would bring it to roughly 6 to 10 weeks.
- GPU: Qwen4 holds one GPU throughout, so 150 to 200 GPU-hours; embedding work adds about 6 GPU-hours
  (378,617 x 0.055 s), in short gpuq jobs.
- Tokens: about 2.6 billion prompt and 0.1 billion completion tokens (local, cost is time only).
- Storage: analysis tables about +0.4 GB; Qdrant about +4.5 GB. On the bot host that takes free space from 19 GB
  to about 14 GB (94% used). Daily dumps grow by about 0.1 GB each.
- After completion the nightly cost is unchanged: it depends on new messages only. Recall searches ten times more
  vectors; latency should be re-measured (6.8 s cold, 2 to 4 s warm today).

## 4. Chronological processing issues

How the code adds older history today (`analysis/pipeline.py`): phase B assigns a channel from its oldest message
forward to the seam (where the 30-day window began), then `seam()` rebuilds the first 200 messages after the seam so
conversations crossing it join up. Processing is forward in time within each phase, so no message is decided with
knowledge of later ones. The issues:

1. Phase B is all or nothing per channel. It starts at the oldest message, so coverage grows from October 2025
   forward and leaves a gap up to the seam until the whole channel is done. There is no way to add "the previous
   three months" first, which is what a staged expansion needs.
2. Conversation identities at seams. The seam rebuild can merge an older conversation with one that already exists
   after the seam. Rebuilds keep the old id when a new cluster mostly overlaps it and record the rest in
   `analysis.lineage`, but anything keyed by a conversation id near the seam can change: Observer candidate keys
   (`conv:<id>`), review notes and the repeat penalty, and Chronicle snapshots. Message ids, which all evidence
   uses, do not change. Affected: conversations within the first 200 messages after each seam per channel.
3. Cold window starts. A window's first messages are decided without memory of conversations already running when
   it begins (the assigner's memory is 7 days). The seam rebuild repairs this only at the later edge, so each window
   start needs the rebuild that the next older window's completion triggers.
4. Relations. Candidates are drawn within 30 days in both directions of touched conversations, so newly added
   history gains relations to existing later conversations. Existing relations of untouched conversations are not
   recomputed, so a `continues` that should now point to a newly added older conversation is only found from the
   older side. Explicit cross-conversation replies are a live view (`analysis.reply_links`) and fill in by themselves.
5. Corrections. Accepted corrections pin assignments; rebuilds never move them. None are accepted today. Proposed
   corrections on conversations a seam rebuild changes are not marked obsolete automatically.
6. The coherence audit. It audits every new conversation of 150 or more messages. The audit probe
   (`experiments/audit_probe/`) shows its "over-merged" verdicts are mostly an artefact of how it presents the
   boundary (216 of 235 reverse when the same model sees the messages in order). Backfilling would generate hundreds
   of such proposals for historical sittings. Coherence audits should skip backfilled conversations, or use the
   contiguous presentation, before expansion starts.
7. Derived products:
   - Lore and the Culture Atlas already read the whole history from the views; unaffected.
   - Chronicle: more conversations reach a complete 14-day horizon and relations accumulate. Snapshots will show
     many changes, which is expected and is what snapshots are for. Prominence percentiles are per week and do not
     change for weeks already covered.
   - Observer: retrospective issues for older weeks become possible (mandate phase D) once a week is covered.
     Issues already drafted keep their evidence, but candidate keys near a seam may need the lineage map.
   - Recall: the coverage note grows; quality on older material is unmeasured.
   - Member names: the assigner sees current display names, not the names members used at the time.

## 5. Proposed stages

Each stage is a window processed forward in time, followed by a seam rebuild at its later edge, then checks, then a
decision to continue. Nightly operations run first every night with the incremental work; the stage uses what is
left of the budget.

| stage | window | messages (thousands) | nights at 2.5 hours | notes |
|---|---|---|---|---|
| 0 | code and audit changes below; no new history | 0 | 0 | tested on the scratch database |
| 1 | 2026-10-01 to the current seam | about 69 | 12 to 18 | the most recent unseen history; Observer W40 to W47 become possible |
| 2 | 2026-07-01 to 2026-10-01 | about 97 | 16 to 26 | a quarter |
| 3 | 2026-01-01 to 2026-07-01 | about 155 | 26 to 40 | half a year |
| 4 | 2025-10-01 to 2026-01-01 | about 58 | 10 to 15 | the server's first months |

Stage nights assume the largest channel is not split. Splitting it by windows run in parallel (section 6, item 2)
divides its share by the number of windows. Weekend budgets of 8 hours would shorten each stage by about half.

Checks after each stage, all counts:

- seams: explicit replies crossing each seam that end up in different conversations, against the rate elsewhere;
- nightly: run duration and the next morning's state unchanged (no deferred derive, no failed containers);
- identities: Observer and Chronicle keys that changed through lineage;
- audit: zero coherence proposals on backfilled conversations, or proposals from the corrected presentation only;
- storage on both hosts; Recall latency;
- a small blind sample of assignments in the new window, labelled by an admin in the existing annotation tool.

## 6. Code changes before stage 1 (not yet made)

1. Bounded phase B (`backfill --from DATE`): for each channel, set `backfill_through` to the last message before
   DATE (when it is lower), run phase B up to the seam, rebuild the seam, then move the seam to that point so the next
   stage runs `--from` an earlier date. No migration: the seam already means "everything after this is assigned".
   `backfill_complete` becomes true only when a stage starts at the channel's first message.
2. Optionally, parallel windows for the largest channel: the same mechanism with several windows at once, each
   seam rebuilt after the window before it finishes.
3. Coherence audits skip backfilled conversations (or switch to the contiguous presentation; see the audit probe).
4. Proposed corrections whose conversation a seam rebuild changed are marked obsolete.
5. The lineage map is applied to Observer keys and review notes when an issue is refreshed.

## 7. Decisions needed

- Approve stage 0 (code changes, tests on the scratch database, no new history).
- Then stage 1 at the nightly budget, or with weekend budgets.
- Bot host disk: the expansion would bring it to about 94% used. Free space first (old images and build cache are
  the owner's call) or move Qdrant's storage.
