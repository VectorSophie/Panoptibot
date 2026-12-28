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
