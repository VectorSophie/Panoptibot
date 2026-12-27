# Recall evaluation (known-item, bounded experiment)

Does `/recall` find the conversation a member is trying to remember, and which retrieval helps? Runs on the GPU host
against the production graph, with private outputs. It prints metrics only and imports runtime code (never the
reverse).

```bash
cd <checkout> && ANALYSIS_ENV_FILE=.env.analysis RECALL_EVAL_DIR=<private dir> \
  .venv/bin/python experiments/recall_eval/run.py queries   # local LLM writes the queries
  .venv/bin/python experiments/recall_eval/run.py score     # every system on every query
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

## Results

See the DEVLOG entry of 2026-12-27.
