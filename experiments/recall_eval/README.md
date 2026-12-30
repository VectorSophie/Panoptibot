# Recall evaluation (known-item, bounded experiment)

Does `/recall` find the conversation a member is trying to remember, and which retrieval helps? Runs on the GPU host
against the production graph, with private outputs. It prints metrics only and imports runtime code (never the
reverse).

```bash
cd <checkout> && ANALYSIS_ENV_FILE=.env.analysis RECALL_EVAL_DIR=<private dir> \
  .venv/bin/python experiments/recall_eval/run.py queries   # local LLM writes the queries
  .venv/bin/python experiments/recall_eval/run.py score     # every system on every query
  .venv/bin/python experiments/recall_eval/run.py real      # every system on the admins' own queries
```

- Items: 120 titled conversations, 40 from each of three size bands (10 to 29, 30 to 99, 100 or more messages),
  seed 20261227.
- Queries: three per item, written by Qwen4 from an excerpt, as a member who half-remembers it might type them.
  - gist: paraphrased. A gist sharing any 4-word sequence with the conversation is counted as leaky and excluded
    from the metrics.
  - fragment: a half-remembered detail.
  - who_when: participants and a vague time.
- Systems, each ranked at conversation level:
  - `dense`: production. Qwen3-Embedding message hits grouped by conversation, best hit first.
  - `dense_top3`: the same hits, scored by the sum of the top three similarities.
  - `bm25`: lexical BM25 over member messages.
  - `hybrid`: reciprocal rank fusion of dense and bm25 (k = 60).
  - `hybrid_filtered`: hybrid, then the people and date range the local model parses from the query, applied as a
    filter. If the filter leaves nothing, the unfiltered list is used.
- Metrics: recall@1, recall@4 (the four cards `/recall` shows) and MRR, per query kind.

Synthetic queries are a proxy. They compare systems on finding the right conversation, not on whether real questions
are answered with enough context. That needs the admins' own questions.

## Results (2026-12-27)

Queries: 120 items and 360 queries, with no leaky gists. Qwen4-35B-A3B wrote them without thinking, at
temperature 0.4, seed 20261227. Qwen3-Embedding-4B rev 5cf2132a served the embeddings on CPU. Production graph as of
2026-12-27. Recall@4 by query kind (gist, fragment, who and when, all):

- dense (production): 0.658, 0.975, 0.367, 0.667. MRR overall 0.597.
- dense with the top three hits summed: 0.633, 0.592, 0.375, 0.533. Large conversations crowd out the rest.
- BM25: 0.375, 0.992, 0.167, 0.511.
- hybrid: 0.592, 0.983, 0.358, 0.644.
- hybrid with LLM-parsed filters: 0.592, 0.983, 0.492, 0.689.
- dense with LLM-parsed filters: 0.658, 0.975, 0.525, 0.719. MRR 0.643.
- dense with rule-parsed filters (`recall.hints`, now in production code): 0.658, 0.958, 0.542, 0.719. MRR 0.640.

One scoring run was lost to a dropped tailnet connection, and the calls are now retried.

## Real queries (2026-12-28)

The admins' own questions are the evaluation synthetic queries cannot replace. Each goes into the private
`real_queries.json` in `RECALL_EVAL_DIR` (never the repository):

```json
[{"query": "what the admin typed", "asked": "2026-12-28", "wanted": ["<jump link or message id>"],
  "observed": "what /recall showed, in a few words", "verdict": "found | partly | missed"}]
```

`run.py real` ranks every system on them as of the date asked and prints, per query, the admin's verdict, how many
of the wanted messages are in the conversation graph (a miss outside the graph is a coverage problem, not a
retrieval one) and each system's rank. With a handful of queries these are cases to learn from, not metrics.

## Why the admins' paraphrased query missed (2026-12-28)

`representations.py trace` on the two real queries, with production's vectors:

- Query A (one slang word that the incidents' messages use) found both incidents: their linked messages rank 1
  and 2 among all messages.
- Query B, a paraphrase of A with no shared wording, missed both. Both conversations were in production's 100-hit
  candidate pool, at conversation ranks 15 and 16. Message similarities: 0.539 at rank 1, 0.521 at rank 4, 0.492 for
  the incidents' best messages (median 0.294). The message with the slang word ranks about 8,000th: the embedder does
  not connect the slang with its meaning. The failure is ranking among close candidates, not candidate recall.

Pooled retrieval units built from the same message vectors (mean-pooled, CPU only) do not help:

| unit | all r@4 | gist | fragment | who and when | query B ranks |
|---|---|---|---|---|---|
| message (production) | 0.672 | 0.658 | 0.983 | 0.375 | 15, 16 |
| window of 8 | 0.517 | 0.475 | 0.733 | 0.342 | 12, 29 |
| reply passage | 0.469 | 0.492 | 0.600 | 0.317 | 18, 22 |
| level-1 subtopic | 0.519 | 0.533 | 0.692 | 0.333 | 17, 38 |
| conversation | 0.297 | 0.292 | 0.350 | 0.250 | 15, 150 |
| hierarchical (best of message, window, subtopic) | 0.658 | 0.600 | 0.975 | 0.400 | 23, 28 |

Averaging vectors dilutes the one message that matches. Embedding a window's text is different (the model reads the
messages together) and needs the GPU; it is not measured yet. The next comparison is `rerank.py`: the local model
reads production's top 20 candidates (title and the passages around their best hits) and judges each against the
query, on the real queries, a stratified 120-query subset of the benchmark (regressions) and 60 synthetic
event-level queries ("something that happened"). Results below.

## Contextual reranking (2026-12-28)

`rerank.py score`: production's top 20 conversations, each judged 0 to 3 against the query by the local model
(Qwen4-35B-A3B, reasoning off, at most 50 tokens) from its title and the passages around its two best hits. Then
they are re-sorted by the mark, with production's order breaking ties. Event queries are model-written
descriptions of a happening; 14 of 60 were dropped as leaking the conversation's wording, leaving 46.

| set | n | production r@4 | reranked r@4 | production MRR | reranked MRR |
|---|---|---|---|---|---|
| real (the admins' pair) | 2 | 0.500 | 1.000 | 0.533 | 1.000 |
| fragment | 40 | 1.000 | 1.000 | 0.958 | 0.988 |
| gist | 40 | 0.650 | 0.850 | 0.560 | 0.743 |
| who and when | 40 | 0.325 | 0.525 | 0.287 | 0.482 |
| event | 46 | 0.174 | 0.304 | 0.120 | 0.225 |

The paraphrased real query's incident moved from rank 15 to rank 1, and no set got worse. Cost: 20 short calls per
query, 3,360 calls and 632 model-seconds for the 168 queries (about 0.19 s each, 8 in flight). Limits:
- the benchmark and event queries were written by the same model family that judges them, which may flatter it;
- the real set is two queries;
- reranking can only reorder production's top 20. Event queries whose conversation is not among those 20 stay
  missed (event r@4 is still 0.30).

Deploying it means `/recall` depends on the GPU host's model being loaded at question time. That needs a fallback
to the present order and a latency budget, so it is a decision for the admins ([decisions](../../docs/decisions.md)).

## Reranking integrated, measured (2026-12-29)

Approved by the admins as an experiment, disabled in production until they see these numbers. The bot asks the GPU
host's query service (`POST /rerank`, only when that service is started with `RERANK_SERVE=1`) to mark its top 30
conversations, sending only ids; the service reads the passages through the views and answers only if the model is
already loaded in llama-swap, two requests at once, within 20 seconds. On anything else the bot keeps its own order
and its note says so (`RECALL_RERANK=1` turns it on; it is off). `integration.py` runs each query the production
way (embedding, Qdrant, grouping by active conversation) and then through the bot's client against a test instance
of the service on another port, so the production service was not touched.

Quality (all sets of `rerank.py`, the model idle otherwise):

| set | n | r@4 before | r@4 after, top 20 | r@4 after, top 30 | MRR before | MRR after, top 30 |
|---|---|---|---|---|---|---|
| real (the admins' pair) | 2 | 0.500 | 0.500 | 1.000 | 0.521 | 1.000 |
| fragment | 40 | 1.000 | 1.000 | 1.000 | 0.938 | 0.975 |
| gist | 40 | 0.600 | 0.775 | 0.825 | 0.505 | 0.685 |
| who and when | 40 | 0.325 | 0.525 | 0.525 | 0.265 | 0.465 |
| event | 46 | 0.130 | 0.283 | 0.326 | 0.113 | 0.262 |

The admins' missed incident now sits at rank 24 before reranking, outside a top-20 window: 11 of the 23
conversations above it start before the 30-day window, so stage 1's older history pushed it down (it was 15 on
2026-12-28). With 30 candidates it comes first, and the window is now 30. Both real queries stay as regression
examples.

Latency and failure (top 30 unless stated; seconds the bot waits for the reranking, on top of the search):
- Idle, one query at a time: median 4.3, at most 4.7. The full quality run: median about 6, p90 about 7.8; 1 of
  168 ran past the 20-second budget and kept its order.
- Two at once: median 6.1. Four at once: 4 of 9 refused at once as busy (503) and kept their order, the rest
  answered within 6.6.
- A 2-second budget on the bot side: all 9 kept their order after exactly 2.0 seconds.
- Model not loaded: all 9 kept their order immediately (0.0 seconds); nothing was loaded.
- Contention (top 20, while discovery for the Observer kept 8 long reasoning requests running on the same model):
  one at a time, 4 of 9 hit the 20-second budget; four at once, all 9 fell back. The nightly run uses the same
  model, so during the night reranking will mostly fall back.

A Qdrant request failed once during these runs (the tailnet drops a connection now and then). `R.search` in
production does not retry, so `/recall` would answer "Qdrant is unreachable" for that question; the benchmark now
retries as the evaluation does.

## In production, and the archive-growth problem (2026-12-30)

The admins approved opportunistic reranking. Deployed 2026-12-30 (`RERANK_SERVE=1` and
`RERANK_METRICS_URL` in a drop-in for the GPU host's query service, `RECALL_RERANK=1` for the bot; rollback is
the drop-in removed and the flag at 0, and the previous bot images are tagged `rollback-621b1ba` and
`rollback-a209b44`). Changes before deployment, each with tests:

- The service declines at once when other work uses the model: it reads vLLM's running and waiting request counts
  from the backend port (which cannot trigger a load, unlike llama-swap's upstream route) and answers 503 "model
  busy" when anything is queued or four or more requests are not its own. With 8 synthetic requests running, 9 of
  9 queries fell back in 0.01 to 0.02 seconds; before, during contention, 4 of 9 waited out the 20-second budget.
- Qdrant search retries a refused connection, a timeout or a 5xx up to three times (10 seconds each, 0.5 and 1
  second apart); a 4xx fails at once. Through a local proxy dropping connections: one or two drops recovered on
  the next try, three gave "Qdrant is unreachable" after three tries.
- Fallbacks name their reason, and each `/recall` writes one record to `logs/metrics` (result, seconds, search
  tries, candidates, reranking outcome and seconds; never the query).
- Checked through the production code path against a test instance: no token and a wrong token get 401; 7 of 7
  date and channel filtered searches stayed inside their filter, reranking only permuted what the filter let
  through, and a fallback kept the order exactly; the service stopped gave "unreachable" at once and reranking came
  back when it restarted; the model unloaded gave "model not loaded" at once with nothing loaded, and reranking came
  back when another job loaded it.
- From inside the bot container, two synthetic queries end to end: 5.9 and 6.1 seconds with reranking (4.1 of it
  the reranking), 1.8 seconds when the model was busy (fallback in 0.05). Real admin latency (p50, p95) will come
  from `logs/metrics` once there are enough queries; there were none yet at deployment.

Retrieval at depth (`depth.py`, every query set, 2,000 message hits per query, cheap orderings, no GPU). Most
failures happen before reranking: in the quality run with reranking, 17 of the 18 who-and-when misses and 28 of the
33 event misses were not among the 30 candidates at all, against 1 and 5 that the reranker had and left out.
Candidate recall of the production order (best single hit) at depth:

| set | at 10 | at 30 | at 50 | at 100 |
|---|---|---|---|---|
| fragment | 1.000 | 1.000 | 1.000 | 1.000 |
| gist | 0.700 | 0.900 | 0.950 | 1.000 |
| who and when | 0.425 | 0.600 | 0.750 | 0.900 |
| event | 0.196 | 0.413 | 0.478 | 0.630 |

Archive growth, same queries and labels (only queries whose answer lies inside the smallest slice; the slices are
the messages since 1 December, 15 November, 1 November, 1 October, and all indexed, 26,698 to 54,063 vectors and
1,685 to 3,090 conversations): under the production order the admins' missed incident falls 13, 16, 18, 21, 24;
the median who-and-when rank 9 to 22; the median event rank 30 to 53. The decline follows the size of the pool, so
at the full archive (about eight times today's index) such answers would be far outside any reranking window.

Cheap orderings: BM25 alone is weak (event 0.02 at 30) and fused with the dense order it hurts events badly; sum of
the three best hits helps who and when but loses exact quotations (fragment 0.82 at 30). Reciprocal rank fusion
over a conversation's hits holds up as the archive grows (the incident at rank 1 to 3 in every slice, the median
who-and-when rank 5 to 8) but loses exact quotations at the top (fragment 0.43 at 4). Interleaving the production
order with that fusion keeps both: fragment 0.95 at 4 and 1.0 at 10, gist 0.95 and who and when 0.725 at 30
(against 0.90 and 0.60), events 0.37 (against 0.41), and the incident at rank 2 to 5 as the archive grows. The
reranker now reads that interleaved window; a fallback keeps the production order. End to end with reranking,
against the plain top 30: gist 0.775 to 0.80 at 4, who and when 0.55 to 0.575 (MRR 0.444 to 0.523), events 0.283
to 0.326, fragment and the real queries unchanged at 1.0, latency the same (median 6 to 7 seconds). Deployed
2026-12-30.

No reranking model is downloaded on the GPU host (none was cached), so a small cross-encoder could not be tried
without a new acquisition; see the model program proposals, revision 1b.

## Small rerankers (2026-12-30)

Two open-weight rerankers, downloaded with pinned revisions for a bounded inference-only comparison (approved
2026-12-30; no training, nothing deployed): Alibaba-NLP/gte-multilingual-reranker-base (revision 9ba3cad, Apache-2.0,
a 306M encoder cross-encoder, 70+ languages, about 600 MB) and Qwen/Qwen3-Reranker-0.6B (revision e61197e, Apache-2.0,
a 0.6B decoder answering yes or no, 100+ languages, about 1.2 GB). bge-reranker-v2-m3 was passed over for size (2.3 GB
of float32 weights) and jina-reranker-v2 for its non-commercial licence. `small_rerank.py` shows every reranker a
candidate the way production shows the generative one (title when not stale, passages around its two best hits,
1,024 tokens), over the same 168 queries as `depth.py` (40 each of gist, who-and-when and fragment from the
benchmark, 46 event queries, the admins' 2 real ones). GPU runs went through gpuq.

Whole archive, share found in the top 4 / mean reciprocal rank:

| pipeline | event (46) | gist (40) | who and when (40) | fragment (40) | real (2) |
|---|---|---|---|---|---|
| max (production order) | .13 / .09 | .55 / .49 | .33 / .26 | .98 / .93 | .5 / .14 |
| mix (interleaved, deployed window) | .11 / .08 | .55 / .50 | .33 / .28 | .95 / .93 | .5 / .31 |
| qwen4@30 (deployed rerank, when the model is loaded) | .26 / .23 | .85 / .78 | .60 / .56 | .95 / .96 | 1.0 / .75 |
| gte@30 | .24 / .20 | .83 / .75 | .63 / .56 | 1.0 / 1.0 | .5 / .27 |
| gte@100 | .33 / .24 | .85 / .72 | .68 / .57 | 1.0 / 1.0 | .5 / .28 |
| qwen3r@100 | .15 / .15 | .88 / .75 | .63 / .54 | 1.0 / .98 | .5 / .53 |
| gte@100+mix (fused) | .22 / .14 | .80 / .67 | .58 / .52 | 1.0 / .97 | .5 / .27 |
| gte@100 then qwen4 on its top 30 | .50 / .40 | .95 / .89 | .78 / .69 | .98 / .96 | 1.0 / 1.0 |
| qwen3r@100 then qwen4 on its top 30 | .52 / .43 | .95 / .90 | .73 / .66 | .95 / .94 | 1.0 / .75 |

What the shortlist holds: gte's top 30 out of 100 contains the wanted conversation for .52 of event, .98 of gist and
.88 of who-and-when queries, against .30, .90 and .70 for the deployed window (mix's top 30). The admins' two real
queries: production order ranks 4 and 36; the deployed rerank 1 and 2; gte alone 2 and 15; gte then qwen4 1 and 1.

As the archive grows (same queries and labels, those whose answers lie inside the smallest slice; 33 event, 26 gist,
31 who-and-when), top 4 from the 2026-12-01 slice to everything: max .18 to .15 (event), .65 to .50 (gist), .36 to
.32 (who and when); gte@100 .42 to .33, .85 to .77, .68 to .65. gte loses less than the order it reranks, and its
lead over production holds at every size.

Resources: gte on GPU scores 100 candidates in 0.1 s (26,740 pairs in 27 s), 594 MB resident and 955 MB at peak; on
CPU (16 threads) 3.1 s for 30 and 10.2 s for 100, 2.4 GB of RAM. Qwen3-Reranker on GPU takes 0.67 s for 100 and
10.7 GB at peak (batch 16); on CPU 26 s for 30 and 93 s for 100: not usable there. Both load in 4 to 5 s.

Reading: a small cross-encoder over a wider pool fixes most of what the deployed reranker fixes, without the large
model, and is better on events and who-and-when; it is weaker on one of the admins' two real queries (rank 15 against 2).
Used as the stage before the generative rerank it gives the best result everywhere: widening the pool to 100 and
cutting it with gte puts more right answers in front of the large model. Fusing gte with the old order hurts.
Qwen3-Reranker is not better than gte here and costs far more. Caveats: event and benchmark queries are
machine-written from the conversations they look for; the real set is two queries; labels are conversation-level;
titles are generated text and can help gist queries. Not deployed. A proposal, for the admins: gte on the GPU host
next to the embedder (about 600 MB of GPU memory, always loaded), candidates widened to 100, gte's order as the
fallback when the large model is unavailable and its top 30 as the large model's input when it is.
