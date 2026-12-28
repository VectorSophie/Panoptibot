# Decisions, approvals and reviews: the living record

What the admins have approved, what still needs their decision, what only their review can supply, and which work
waits on which. Updated whenever one of these changes; the history of each item is in [DEVLOG](DEVLOG.md). Private
content never appears here.

Last updated 2026-12-28.

## Approved and done

| date | approval | state |
|---|---|---|
| 2026-12-17 | Spec 2 stages 1 to 4 (analysis store, graph pipeline, corrections, audit, admin `/recall`) | deployed |
| 2026-12-17 | 30-day expansion of all channels, nightly with a 3-hour budget | done 2026-12-24, nightly since |
| 2026-12-27 | Weekly Observer and the analytical reports as private drafts | five drafts (W48 to W52), three reports |
| 2026-12-28 | Deploy `/recall` name and date narrowing | deployed and verified; rollback images tagged |
| 2026-12-28 | Do not accept the 142 audit split proposals in bulk | none accepted |
| 2026-12-28 | Audit: judge coherence in context; mark the 142 proposals obsolete keeping provenance | done: obsolete, with previous status and reason in each row; the contiguous presentation is live on the GPU host from the next weekly audit |
| 2026-12-28 | Historical expansion stage 0: implementation and scratch-database tests | done: bounded `backfill --from`, the seam moves down per stage, phase B without `--from` is refused, rebuilds make proposals about changed conversations obsolete (migration 008, not yet in production), drafts record rebuilt conversations |

## Decisions still needed

| decision | recommendation | blocks |
|---|---|---|
| Deploy migration 008 to production (one additive SECURITY DEFINER function) | yes, with a dump first; it is needed before the first stage's seam rebuild, and the code skips it until then | expansion stage 1 |
| Start expansion stage 1 (October 2026 up to the current seam, about 69,000 messages, 12 to 18 nights at the current budget) | after migration 008 and the storage change below | Observer W40 to W47, Chronicle horizons, significance labels |
| Storage on the bot host (92% used, 19 GB free) | exclude `/var/lib/docker` from Timeshift; see below | expansion stage 1 |
| Training on Discord content ([model program proposals](superpowers/plans/2026-12-27-model-program-proposals.md), section 2) | option 2, after you review the updated proposals | every learned model |
| Publishing any Observer issue | not before the review below | all public posting |

Storage, investigated 2026-12-28 (nothing deleted or changed):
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
| The five draft issues, through their review pages (marks saved as a file, `notes` imports them) | the first reference labels for selection, interestingness, the screen, the narrator, interpretation and missing material | started by the admins 2026-12-28; no notes imported yet |
| Screened-out material (ten per issue shown first) | the screen's false-positive rate, which decides whether it is too aggressive | waiting |
| Lore: about thirty expressions shown first | which "internet vocabulary" means something here, which unrecognised words are the server's own; sets the specificity threshold | waiting |
| Chronicle and Atlas pages | whether "mattered" and the activity-normalised ties match the admins' sense of the server | waiting |
| Real `/recall` questions | the only real retrieval evaluation; intake is ready (`experiments/recall_eval`, `real_queries.json`) | two were mentioned on 2026-12-28 but did not arrive with the message |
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
- Independent of any review (in progress or done): stage 0 code; the second screening opinion, which orders the
  review and needs one GPU free; deterministic verifier additions (numbers in words, done: it flags 6 of 47 passing
  baseline sections, which the review will show to be errors or idioms).
