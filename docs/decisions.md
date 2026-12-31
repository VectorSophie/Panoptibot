# Decisions, approvals and reviews: the living record

What the admins have approved, what still needs their decision, what only their review can supply, and which work
waits on which. Updated whenever one of these changes; the history of each item is in [devlog](devlog.md). Private
content never appears here.

Last updated 2026-12-31.

## Approved and done

| date | approval | state |
|---|---|---|
| 2026-12-17 | Spec 2 stages 1 to 4 (analysis store, graph pipeline, corrections, audit, admin `/recall`) | deployed |
| 2026-12-17 | 30-day expansion of all channels, nightly with a 3-hour budget | done 2026-12-24, nightly since |
| 2026-12-27 | Weekly Observer and the analytical reports as private drafts | five drafts (W48 to W52), three reports |
| 2026-12-28 | Deploy `/recall` name and date narrowing | deployed and verified; rollback images tagged |
| 2026-12-28 | Do not accept the 142 audit split proposals in bulk | none accepted |
| 2026-12-28 | Audit: judge coherence in context; mark the 142 proposals obsolete keeping provenance | done: obsolete, with previous status and reason in each row; the contiguous presentation is live on the GPU host from the next weekly audit |
| 2026-12-28 | Historical expansion stage 0: implementation and scratch-database tests | done: bounded `backfill --from`, the seam moves down per stage, phase B without `--from` is refused, rebuilds make proposals about changed conversations obsolete, drafts record rebuilt conversations |
| 2026-12-28 | Migration 008, after a verified dump | deployed: the dump restored into a throwaway Postgres with identical table counts and is mirrored; the GPU-host role can execute the function and the ML role cannot; corrections unchanged; ingestion, `/recall`, access checks and doctor verified after the restart. Rollback: drop the function and its `schema_migrations` row, or restore the dump; previous bot image tagged `rollback-b52cf81` |
| 2026-12-28 | Clear the uv download cache and unused Docker build cache | done: 17.4 GiB of cache files removed (5 GB freed, the rest is hard-linked into environments, which still work) and 0.7 GB of build cache; images, volumes and recovery points untouched. Disk: 90% used, 24 GB free |
| 2026-12-28 | Exclude Docker's database volumes from Timeshift, after checking backups | checked: Postgres has a nightly dump (14 kept, mirrored to the GPU host, restore verified today); Qdrant holds only derived vectors that every derive run re-creates from the database. Only the two production volumes need excluding. Not yet applied: the config is root's (see below) |
| 2026-12-28 | Expansion stage 1 (October 2026 to the boundary), conditionally | conditions met (performance baseline and lanes, storage, migration and backups); armed in the nightly unit from 2026-12-29 04:00 KST, inside the 3-hour budget. First night: the nightly run took 17 minutes, then the stage assigned 16,622 of 69,446 messages in 2 h 36 min in 12 lanes. Not beyond stage 1 without a report |
| 2026-12-28 | Real `/recall` queries as paired regression examples | recorded privately with incomplete relevance marked as such |
| 2026-12-28 | Fix the coverage indicator and the duplicated message | fixed with regression tests and deployed |
| 2026-12-29 | Investigate the Observer's editorial architecture: discovery before narration, a modular Wrapped-like issue, four substantially different approaches, the comparison's defects, a bounded comparison of the larger local models | done: [publication experiment](../experiments/observer_wrapped/README.md); formats and model comparison pages in the bundle. Defects traced (prose inside JSON strings cut at quotations; W52's original built before the week ended) and guarded. Production writer unchanged; originals and every earlier variant kept |
| 2026-12-29 | Implement `/recall` reranking with automatic fallback, disabled until measured | done and measured ([results](../experiments/recall_eval/README.md#reranking-integrated-measured-2026-12-29)); not enabled |
| 2026-12-30 | Opportunistic reranking in `/recall`: never load the model, decline when busy, retry Qdrant, verify, deploy with rollback, record aggregates | deployed 2026-12-30 ([measurements](../experiments/recall_eval/README.md#in-production-and-the-archive-growth-problem-2026-12-30)): declines in 0.01 to 0.02 s when other work uses the model, Qdrant retried up to three times, permissions, filters, fallback order, concurrency and recovery checked; the reranker reads an interleaved window that holds up as the archive grows; one metrics record per query, never the query. Rollback: drop-in removed and `RECALL_RERANK=0`; images `rollback-621b1ba`, `rollback-a209b44` |
| 2026-12-30 | Approach A (minimal) as the Observer's default direction | `observer build` makes the minimal layout by default; conversations chosen against the admins' reference examples, facts by interest, novelty and one per family; captions keyed on the fact's identity (the W48 return fixed, five more errors found and fixed). Next private issues built: see the review list |
| 2026-12-30 | Resolve the three screening cases and look for leaks independently | done: two quoted the very message the screen excluded (screened line numbers were applied to the wrong lines for facts), one leaked through generated descriptions; both routes fixed. The 2026-12-29 enforcement audit was wrong (same numbering). [Details](../experiments/observer_wrapped/README.md#approach-a-in-production-2026-12-30) |
| 2026-12-30 | Synthetic claim-verification cases while marks are outstanding | done ([results](../experiments/claim_check/README.md)): the local model without thinking caught all 43 perturbations with 1 false alarm in 43; kept apart from human judgements |
| 2026-12-29 | Editorial correction of the Observer's writing: try several genuinely different approaches on the same material, keep the originals, put the alternatives in the review bundle | done: six versions per week beside the original and `headlines-v2`, in a blind comparison page in the bundle; causes measured ([style experiment](../experiments/observer_style/README.md)). Production writer unchanged until your choice |
| 2026-12-30 | A scoped history rewrite of `analysis-core/production`, after an audit, with a private backup and verification, and preventive controls | done: the full history was audited by the new privacy check and a local-model review; the four commits unique to the branch that held private details were rewritten (examples' descriptions, an incident topic word in two commits, an admin's query phrase, a member figure in code, a test and a commit message), pushed with a lease, verified from a fresh clone (tip tree unchanged, other branches untouched). Recovery bundle in private storage on both machines. The old commits stay readable by hash on GitHub until it purges them. Older commits shared with `master` were not rewritten: see below. Controls: `dev/privacy_check.py` as pre-commit and pre-push hooks and in `dev/check.sh`, private lists built outside the repository, and a local-model review of every pushed line ([privacy](privacy.md#this-repository-is-public)) |
| 2026-12-30 | Conservative exclusion when screening runs disagree and either names a severe category; editorial disagreements kept for review; independent regression tests for both leak mechanisms; contaminated drafts isolated | done: two sampled repeat screens per publishable candidate, severe dissents exclude (whole candidate or lines), editorial ones are badged on the review page; `tests/test_observer_screen_audit.py` rebuilds the permitted set from the prompts alone and fails on either old defect; 18 stores (90 issues) marked contaminated |
| 2026-12-30 | Up to two small open-weight rerankers for bounded local inference experiments, no deployment before reporting | downloaded (Apache-2.0, pinned revisions): Alibaba-NLP/gte-multilingual-reranker-base (a 306M encoder cross-encoder) and Qwen/Qwen3-Reranker-0.6B (a 0.6B decoder scoring yes or no). Results in [recall_eval](../experiments/recall_eval/README.md#small-rerankers-2026-12-30) |
| 2026-12-30 | Analytical discovery as the main development objective, with evaluation, a private browser and integration as optional families | twelve families in `findings.py`, nulls for four, a private browser in the bundle, the publishable families offered to the minimal Observer ([discoveries](../experiments/discoveries/README.md)) |
| 2026-12-31 | A 2026 Wrapped special edition, built quickly from existing infrastructure, reviewed privately | done as a private draft ([wrapped_2026](../experiments/wrapped_2026/README.md)); the provisional edition was posted to the admin channel on the admin's request (pings off, marked as a preview); the public edition, figures to 21:50 KST, was posted to the wrapped channel at 22:00 KST on the admin's approval |
| 2026-12-31 | A wrapped channel for Wrapped posts | recorded in the bot's configuration as `WRAPPED_CHANNEL_ID`; the 2026 Wrapped is the first post there |
| 2026-12-31 | Individual Wrapped as `/wrapped` (latest week, month or year; screened quotes of the member's own messages; a Share button to the wrapped channel; palettes and light or dark) | designed (spec); each rollout step (review copy, admin-only, members, Share) needs the admins' go-ahead |
| 2026-12-31 | Rewrite the history shared with `master`, every branch | done: two member display names in old test fixtures, a game name that is also a channel name, a Discord id in an old plan and some old fixture and stopword words were replaced with `[removed]` in every commit; all four branches force-pushed with leases on the old tips; verified from a fresh clone (every branch tip's tree unchanged, the full history passes the privacy check); the three clones reset. Recovery bundle in private storage on both machines. GitHub keeps the old commits readable by hash until it purges them on request |
| 2026-12-31 | Training on derived labels (option 2 in [research](research.md#how-the-models-are-used)) | allowed, per model: Discord content may be model input during training on the GPU host; weights stay there, are never shared, and are retrained on a schedule so that deleted messages and opted-out members drop out. Nothing is trained yet: the first candidate, a sensitivity classifier, needs the admins' review of screen decisions as its labels |
| 2026-12-31 | gte-multilingual-reranker as the first `/recall` reranking stage | deployed: gte orders up to 100 candidates on the GPU host's CPU and the local model marks its top 30 when free; with the model out, gte's order stands. On the CPU because every GPU there is reserved through gpuq. Measured through the production path ([evaluation](evaluation.md#recall)). Rollback: remove the `gte.conf` drop-in of the query service (gte off), or move the service checkout and the bot image back together (the reply format changed) |

## Decisions still needed

| decision | recommendation | blocks |
|---|---|---|
| Apply the Timeshift exclusion (needs root; the two commands are below) | yes, before stage 2 | expansion stage 2 headroom |
| Stage 2 (July to September 2026) | only after stage 1's report and a review of the reconciliation at its seams | Observer for those weeks |
| Publishing any Observer issue | not before the review below | all public posting |

Timeshift exclusion, to be run by the owner (root; it backs the config up first and excludes only the two
production database volumes; existing snapshots age out on their own):

```bash
sudo cp /etc/timeshift/timeshift.json /etc/timeshift/timeshift.json.bak-2026-12-28
sudo python3 -c "import json; p='/etc/timeshift/timeshift.json'; d=json.load(open(p)); d['exclude'] += ['/var/lib/docker/volumes/panoptibot-prod_pg-data/**', '/var/lib/docker/volumes/panoptibot-prod_qdrant-data/**']; json.dump(d, open(p, 'w'), indent=2)"
```

Headroom (Qdrant measured at about 24 KB per message including its indexes, Postgres about 1 KB): stage 1 adds about
1.8 GB, the whole archive about 9.6 GB, leaving about 14 GB free (94%) after everything. Without the exclusion,
Timeshift would also keep copies of the changed volume files in each of its 5 daily snapshots.

Storage, first investigated 2026-12-28 (nothing deleted then):
- Docker uses about 4 GB in total (images 1.9 GB, of which 1.5 GB reclaimable; volumes 1.4 GB; build cache 0.7 GB).
  The databases are small; the expansion would add about 4.5 GB of Qdrant and 0.4 GB of Postgres.
- Timeshift takes a daily snapshot of the root filesystem (5 kept, 40 GB used), excluding home directories but not
  `/var/lib/docker`. Changed database files are copied into every snapshot, so the expansion's growth would be
  multiplied by the number of snapshots kept, and a file-level copy of a running Postgres is not a reliable backup
  anyway (the nightly `pg_dump`, mirrored to the GPU host, is). Recommendation: add `/var/lib/docker/**` to
  Timeshift's exclusions. Reversible, and the largest single protection against filling the disk.
- Other reclaimable space is the owner's to judge: the uv download cache (16 GB, `uv cache prune` keeps installed
  environments working), an unused 300 MB development image, and the Docker build cache. The rollback image tags
  can go once the next deploy is verified.

## Human review still needed

| review | what it gives | status |
|---|---|---|
| The five draft issues, through their review pages or the offline document (`review-bundle.html`, one file with every page; `notes` imports its single save) | the first reference labels for selection, interestingness, the screen, the narrator, interpretation and missing material | started by the admins 2026-12-28. Their feedback (2026-12-28 and 2026-12-29) led to the editorial changes in the [devlog](devlog.md). No notes imported yet |
| Style comparison (in the bundle: per week, eight versions of the same material under shuffled letters, with the key folded away) | which writing approach goes into production, and the first labels for the narrator | reviewed 2026-12-29: none approved, plain the closest start (recorded in the spec); marks not imported |
| Formats comparison (in the bundle: per week, the original and four card-based approaches, blind, each also shown as Discord messages) | which publication approach to develop, and whether an issue with little generated prose works | reviewed 2026-12-30: approach A chosen as the default direction; marks not imported |
| The next issues (W48 to W52 rebuilt in the minimal layout; marks on each card, the left-out list and the issue as a whole) | whether the reference-example selection picks what you would, which becomes the preference labels and more reference examples | built 2026-12-30, waiting |
| Screening cases page (in the bundle, Audit: your three cases and the five other draft sections the leak check flagged) | whether the local model's reading of a leak is right | waiting |
| Model comparison (in the bundle: ten frozen conversations and two weeks of stories, per model, blind) | whether the remaining problems are partly the model's | waiting |
| Screened-out material (ten per issue shown first) | the screen's false-positive rate, which decides whether it is too aggressive | waiting. The second screening opinion ran 2026-12-28: of 273 candidates screened again (two samples each), 61 kept out were found publishable at least once and 12 selected were found unpublishable at least once. Those are shown first; a model's disagreement, not a label. Of the 61, 43 were found publishable in one of two repeats and 17 in both; 47 are conversations. They spread over every category, most often humiliation (43 of 140 kept out for it), private details (20 of 60) and romance (23 of 102), and also self-harm (11 of 43) and mental health (10 of 47), where a repeat's yes changes nothing. A reject-on-any-dissent rule changes none of the 61; it would add the 12 (8 in severe categories), see the decision above. The enforcement check reported on 2026-12-29 (none draws on kept-out material) was wrong: it used the same misapplied line numbers as the drafts. Rechecked 2026-12-30 by message id: four draft sections quoted a screened-out message, and the local model reads four more as paraphrasing screened-out lines (on the screening cases page) |
| Lore: about thirty expressions shown first | which "internet vocabulary" means something here, which unrecognised words are the server's own; sets the specificity threshold | waiting |
| Chronicle and Atlas pages | whether "mattered" and the activity-normalised ties match the admins' sense of the server | waiting |
| Real `/recall` questions | the only real retrieval evaluation (`experiments/recall_eval`, private `real_queries.json`) | two recorded 2026-12-28 (a paired found and missed query); more are welcome, each with the message you wanted |
| Blind conversation labels (sample1 #485 to 544, sample3 #818 to 877) | validation of the graph on this server's chat | waiting since 2026-12-17 |

Missing feedback is never treated as approval, and no label is generated in an admin's place: model opinions (the
screen, the second screening opinion, the local model's reading of an expression) are stored and shown as model
judgments, separately from review notes.

## What waits on what

- Learned selection, interestingness and more reference examples: marks on the next issues. The claim checker on
  real text: the same marks (its synthetic evaluation is done).
- Measuring the screen and changing its strictness: the screened-out review.
- The Lore threshold and the expression classifier: the Lore review.
- Retrieval: real `/recall` questions.
- Significance forecasting (proposal 3.3): expansion stages, then training authorisation.
- Retrospective issues for older weeks (mandate phase D): expansion coverage of those weeks.
- Stage 2: stage 1's report (after its remaining nights) and your decision.
- Training stays on hold; publishing stays disabled.
