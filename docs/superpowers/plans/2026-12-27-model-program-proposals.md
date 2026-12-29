# Model development program: proposals (2026-12-27)

Status: proposals for the admins. Nothing here is approved or running. This document continues spec 1 section 11
(the model program) and the analysis roadmap, informed by what the analytical products now need.

## 1. Six problems, kept apart

They are related, but their objectives and supervision differ, so one score must not stand in for another.

| problem | what it decides | in use now | supervision that exists |
|---|---|---|---|
| conversation assignment | which conversation a message belongs to | Qwen4 DLA+SC (prompted) | IRC gold; Discord blind labels prepared, not labelled |
| semantic similarity | what a text is about, for search, subtopics and relations | Qwen3-Embedding-4B | none on Discord; known-item queries (synthetic) |
| sensitivity | whether material may appear in a publication | Qwen4 screen (prompted) | none yet; admin review of screen decisions would create it |
| editorial interestingness | what is worth a reader's time this week | heuristic plus the Qwen4 read | the Observer's review log (drop, regenerate, edit) |
| historical significance | what mattered in hindsight | Chronicle evidence counts | self-supervised from the future (later references, adoption) |
| personal relevance | what a given member would want to catch up on | none (Catch-up stays off) | implicit engagement (replies, reactions, return visits) |
| cultural importance | which expressions are the community's own | lore statistics | none needed for counts; meaning change needs contexts |

## 1a. Revisions (2026-12-28)

What changed since the first version, from the pipeline and report reviews ([Observer design, sections 6 and
7](../specs/2026-12-27-weekly-observer-design.md#6-review-of-the-pipeline-2026-12-28)) and the
[audit probe](../../../experiments/audit_probe/README.md). Training is still not authorised.

- Labels now have a source. The review pages record per-section verdicts, humour, accuracy, interpretation errors,
  repetition, near misses that should have been in, screen decisions, Lore readings and Chronicle judgments, stored
  with `notes` as labels. Proposals 3.1 (sensitivity) and 3.4 (interestingness) start from these. A few weeks of
  notes are evaluation data, not training data; the order stays measure first, learn later.
- Uncertainty before labels. A second, sampled screening opinion marks where the screen disagrees with itself; the
  review shows those first. The same idea (disagreement between samples or between signals) chooses which Lore
  expressions to ask about. That is the cheap form of active learning: few marks, chosen where they inform most.
- Two significance objectives, kept apart. Chronicle now counts evidence within a fixed 14-day horizon, and
  prominence (observable when a conversation ends) correlates weakly with significance (0.24). Proposal 3.3
  forecasts significance at a fixed horizon from features as of the conversation's end; the Observer's immediate
  interest is proposal 3.4, labelled by editors. They must not share a label or a split.
- Sleepers rested on one model-judged relation each. Any significance label built from judged relations inherits
  the judge's errors, so 3.3 should weight explicit replies and expression adoption (observations) above judged
  relations, and report both.
- The coherence audit's verdicts were an artefact of its presentation. Model judgments used as labels need a
  control set before use, as the probe did; this applies to the screen, the editor's read and the relation judge.
- Lore's "is it known outside the server" is a model reading (Qwen4, from its training data). It is a feature to be
  validated against the Lore review, not ground truth.
- Retrieval: the admins' own queries now have an intake (`experiments/recall_eval`, `real_queries.json`).
  Proposal 3.2 decides from them, not from synthetic queries alone.

## 1b. Revisions (2026-12-30): two ranking problems

Two needs have become concrete, and they are different problems. Neither may borrow the other's labels.

Contextual retrieval ranking (`/recall`). Measured in
[recall_eval](../../../experiments/recall_eval/README.md#in-production-and-the-archive-growth-problem-2026-12-30):
with the same queries and labels, the admins' missed incident fell from rank 13 to 24 as the indexed history
doubled, and most misses (17 of 18 who-and-when, 28 of 33 event) are candidate misses that the generative reranker
never sees. The reranker works inside its window (who and when 0.33 to 0.58 at 4) but needs the model idle, so it
is opportunistic. What exists now without training: an interleaved candidate window (production order and hit
fusion) that holds up as the archive grows, and the opportunistic reranker. Proposals:

- An always-available reranker between search and the generative judge: a small cross-encoder or late-interaction
  model reading the query and a conversation's passages, on CPU or a fraction of a GPU. The objective is ranking
  whole conversations against a fuzzy query, which is not the conversation-assignment task where the earlier
  learned models failed (message to conversation membership). First step, inference only: compare one or two
  pretrained rerankers on the known-item sets for quality and latency. None is on the GPU host, so this needs an
  approved download (a few hundred MB to about 1 GB).
- If a pretrained reranker falls short: fine-tune it on authorised public retrieval data and evaluate on the
  known-item sets. Distilling the generative reranker's marks on this server's conversations is training on
  Discord content and needs the decision in section 2.
- Evaluation stays on the known-item sets at growing archive slices with identical labels, reports candidate
  recall and reranking separately, and adds the admins' real queries as they come.

Editorial preference ranking (the Weekly Observer). Measured in
[observer_wrapped](../../../experiments/observer_wrapped/README.md#after-the-admins-chose-approach-a-2026-12-30):
absolute model ratings put most conversations at the same value; listwise choice kept no control but picks a steady
fraction of whatever it sees, even an all-ordinary pool; pairwise answers depend on order a third of the time;
Bradley-Terry against synthetic controls sets the bar at the floor. The only bar that varied with the week and let
no control through was a comparison, in both orders, against an example the admins chose. So:

- Supervision is human preference: the admins' marks on cards (kept, cut, should have been in) become pairwise
  preferences within a week, and the examples they single out become references. Proposal 3.4 starts from these.
- Until there are enough marks, the production rule is the reference comparison, and the reference set grows from
  the marks; a learned preference model (Bradley-Terry or a small pairwise head on the shared representation) is
  justified only when it predicts held-out marks better than the reference rule.
- Diversity and novelty stay explicit rules after scoring (one card per family of fact, nothing featured in the last
  four issues), not something a model learns.
- Controls stay in every evaluation: synthetic mundane items and the week's rejected conversations, to show that a
  rule can reject.

Both rankings can share the frozen encoder of section 3.6 with separate heads; neither is trained yet.

## 2. The decision that gates training

Roadmap principle 7 says no training on Discord content without explicit authorisation. Every proposal below that
learns from this server's messages needs it. That covers fine-tuning an embedder, a sensitivity classifier on admin
labels, a significance model from later references, an interestingness model from review logs, and any distillation
of Qwen4's decisions. Options:

1. No training on Discord content. Models are trained only on authorised public data, and Discord content is used
   for inference and evaluation. Classifiers would then lack in-domain supervision, which matters most for
   sensitivity and humour.
2. Training on derived labels only, with content used as model input during training on the GPU host. Weights stay
   private, are never shared, and are deleted or retrained when a member opts out, mirroring the derived-data rules.
   This is recommended, scoped per model.
3. Unrestricted. Not recommended.

A decision on option 2 should also cover:

- what happens to trained weights when a message is deleted (retraining on a schedule rather than per deletion is
  the practical answer);
- whether weights may ever leave the GPU host.

## 3. Proposals, in recommended order

### 3.1 Sensitivity: measure before modelling (no training needed to start)

The screen excluded 34 to 45 quotable candidates a week, about a third, mostly romance or sexual content and
humiliation. Its false-negative rate, meaning harmful material let through, is unknown, and that matters most.

- First, admins review screen decisions on the five private drafts. The review page shows every verdict. This gives
  a labelled set of a few hundred decisions and the screen's precision and recall on them.
- Then, if option 2 is chosen: a contextual multilabel classifier, comparing mmBERT-base and XLM-RoBERTa-large as
  spec 1 named, with the excerpt as context and the categories as labels. Evaluation uses a chronological holdout,
  the multilingual subset, and a required recall on the categories admins mark as never publishable.
- Cost: under one GPU-hour per run. The value is a cheaper, calibrated and auditable screen whose threshold can be
  tuned for recall.

### 3.2 Retrieval: decide from the known-item evaluation (see revision 1b)

`experiments/recall_eval` compares dense, top-3 aggregation, BM25, hybrid fusion and parsed filters. Next:

- a small set of real admin questions with the conversations that answer them (an hour of the admins' time);
- an embedding comparison, Qwen3-Embedding-4B against BGE-M3 (spec 1), on the same queries, inference only;
- fine-tuning only if both show a gap that lexical and hybrid methods do not close.

### 3.3 Historical significance: a forecasting model with strict temporal splits

The labels come from the future: whether a conversation is later referenced, replied to across conversations, or
seeds an adopted expression. Features come from the conversation as of its end: content embedding, participants,
reactions, laughter and lore novelty. The task predicts whether evidence arrives within N weeks.

- Leakage control: train on conversations ending before T, label with evidence up to T+N, and evaluate on
  conversations ending in a later window with the same horizon. Never mix horizons.
- It needs the graph over more history, which means the older-archive backfill, and option 2.
- Baselines: Chronicle's evidence counts at the same horizon, and prominence alone. A model that cannot beat
  prominence is not worth deploying.

### 3.4 Editorial interestingness: collect, then learn (see revision 1b)

The review log records drops, regenerations and edits with notes. Pairwise preferences (kept over dropped within an
issue) are the natural supervision.

- A learned ranker is justified only after enough reviewed issues, about thirty: half a year of weekly issues, or
  retrospective issues reviewed in batches.
- Until then the heuristic stays, labelled as one.

### 3.5 Personal relevance (Catch-up): the contextual ranker, gate unchanged

This is the original contextual Transformer ranker: semantic, temporal and statistical features, attention between
candidates, several objectives (relevance to the member, significance, novelty) and several parameter scales.

- Supervision is implicit engagement after an inactivity gap: what a returning member replied to or reacted to.
  Exposure bias needs care, because members respond to what they saw.
- Evaluation follows spec 1: chronological holdouts, multilingual subsets, hard negatives (same-time conversations
  they ignored), ablations, three or more seeds, and CPU and GPU latency. Compare against the pretrained reranker
  and fusion, with CatBoost as the legacy reference only.
- Catch-up stays off until a model passes the gate. This is the largest item: several GPU-days over its
  experiments.

### 3.6 Shared representation

To avoid duplicated work, use one encoder backbone and small task heads:

- sensitivity (multilabel), significance (forecast), interestingness (pairwise) and relevance (listwise);
- the backbone is an existing embedder kept frozen at first. Fine-tuning comes only with option 2 and a measured
  gain;
- distillation and quantisation only for heads that must run on the bot host.

## 4. Deferred, with reasons

- A learned conversation assigner or distilled Qwen4. Assignment works, the blind labels are the missing evidence,
  and distillation is training on Discord content.
- Meaning change of expressions (contextual embeddings of uses per period). This is inference only and could be
  done any time. Lore Evolution needs adoption and lifecycle first, and both exist.
- New large external datasets and large-scale training: not proposed.
