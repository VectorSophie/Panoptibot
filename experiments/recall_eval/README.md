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
