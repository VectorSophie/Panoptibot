# Decisions, approvals and reviews: the living record

What the admins have approved, what still needs their decision, what only their review can supply, and which work
waits on which. Updated whenever one of these changes; the history of each item is in [DEVLOG](DEVLOG.md). Private
content never appears here.

Last updated 2026-12-29.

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
| 2026-12-29 | Editorial correction of the Observer's writing: try several genuinely different approaches on the same material, keep the originals, put the alternatives in the review bundle | done: six versions per week beside the original and `headlines-v2`, in a blind comparison page in the bundle; causes measured ([style experiment](../experiments/observer_style/README.md)). Production writer unchanged until your choice |

## Decisions still needed

| decision | recommendation | blocks |
|---|---|---|
| Apply the Timeshift exclusion (needs root; the two commands are below) | yes, before stage 2 | expansion stage 2 headroom |
| Stage 2 (July to September 2026) | only after stage 1's report and a review of the reconciliation at its seams | Observer for those weeks |
| Enable reranking in `/recall` (restart the GPU host's query service with `RERANK_SERVE=1`, set `RECALL_RERANK=1` for the bot) | yes: it never makes the model load, falls back at once when the model is not loaded, and costs about 4 to 6 seconds when it is. Expect it to fall back during the nightly run and other heavy use of the model | event-level retrieval |
| Which publication approach the Observer takes | from your marks on the formats comparison (the earlier style comparison approved none) | any further issue, and publishing |
| Training on Discord content ([model program proposals](superpowers/plans/2026-12-27-model-program-proposals.md), section 2) | option 2, after you review the updated proposals | every learned model |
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
| The five draft issues, through their review pages or the offline document (`review-bundle.html`, one file with every page; `notes` imports its single save) | the first reference labels for selection, interestingness, the screen, the narrator, interpretation and missing material | started by the admins 2026-12-28. Feedback so far: all five headlines follow one three-part list formula, W49 and W50 most alike (2026-12-28); the writing as a whole is AI-shaped, overproduced and too long (2026-12-29, recorded in the [spec](superpowers/specs/2026-12-27-weekly-observer-design.md#6-review-of-the-pipeline-2026-12-28)). No notes imported yet |
| Style comparison (in the bundle: per week, eight versions of the same material under shuffled letters, with the key folded away) | which writing approach goes into production, and the first labels for the narrator | reviewed 2026-12-29: none approved, plain the closest start (recorded in the [spec](superpowers/specs/2026-12-27-weekly-observer-design.md#6-review-of-the-pipeline-2026-12-28)); marks not imported |
| Formats comparison (in the bundle: per week, the original and four card-based approaches, blind, each also shown as Discord messages) | which publication approach to develop, and whether an issue with little generated prose works | waiting |
| Model comparison (in the bundle: ten frozen conversations and two weeks of stories, per model, blind) | whether the remaining problems are partly the model's | waiting |
| Screened-out material (ten per issue shown first) | the screen's false-positive rate, which decides whether it is too aggressive | waiting. The second screening opinion ran 2026-12-28: of 273 candidates screened again (two samples each), 61 kept out were found publishable at least once and 12 selected were found unpublishable at least once. Those are shown first; a model's disagreement, not a label. Of the 61, 43 were found publishable in one of two repeats and 17 in both; 47 are conversations. They spread over every category, most often humiliation (43 of 140 kept out for it), private details (20 of 60) and romance (23 of 102), and also self-harm (11 of 43) and mental health (10 of 47), where a repeat's yes changes nothing. No change to the screen before your marks; if one comes, the safer rule is to keep out whatever any run keeps out. Enforcement checked across every stored issue and variant (327 pieces, 182 quotations): none draws on kept-out material |
| Lore: about thirty expressions shown first | which "internet vocabulary" means something here, which unrecognised words are the server's own; sets the specificity threshold | waiting |
| Chronicle and Atlas pages | whether "mattered" and the activity-normalised ties match the admins' sense of the server | waiting |
| Real `/recall` questions | the only real retrieval evaluation (`experiments/recall_eval`, private `real_queries.json`) | two recorded 2026-12-28 (a paired found and missed query); more are welcome, each with the message you wanted |
| Blind conversation labels (sample1 #485 to 544, sample3 #818 to 877) | validation of the graph on this server's chat | waiting since 2026-12-17 |

Missing feedback is never treated as approval, and no label is generated in an admin's place: model opinions (the
screen, the second screening opinion, the local model's reading of an expression) are stored and shown as model
judgments, separately from review notes.

## What waits on what

- Learned selection, interestingness, a claim-level checker, and any change to the narrator's voice: the draft
  review.
- Measuring the screen and changing its strictness: the screened-out review.
- The Lore threshold and the expression classifier: the Lore review.
- Retrieval changes beyond the deployed narrowing: real `/recall` questions.
- Significance forecasting (proposal 3.3): expansion stages, then training authorisation.
- Retrospective issues for older weeks (mandate phase D): expansion coverage of those weeks.
- The Observer's production approach: your marks on the formats comparison.
- Stage 2: stage 1's report (after its remaining nights) and your decision.
- On the roadmap, after the draft review gives a reference set: the meaning-level claim check.
- Training stays on hold; publishing stays disabled.
