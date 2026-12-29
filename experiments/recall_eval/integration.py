"""The /recall reranking integration, measured through the code the bot would run (bounded; prints numbers only).

Each query goes the production way (query embedding, Qdrant search, grouping by active conversation) and then
through panoptibot.analysis.recall.rerank against a test instance of the GPU host's service started with
RERANK_SERVE=1 on another port, so the production service is untouched. The bot falls back to its own order on any
failure; these runs say how often, and at what cost.

  quality      every query set of rerank.py (the admins' real queries, the benchmark subset, the event queries):
               first wanted rank before and after, outcome and seconds per query
  load         the same 12 queries at 1, 2 and 4 at once: latency and how many fell back (the service takes 2)
  timeout      12 queries with a 2 second budget on the bot side: how fallback behaves when the model is slow
  unavailable  12 queries with the model unloaded: the service must answer at once and nothing may load

Env: ANALYSIS_ENV_FILE, RECALL_EVAL_DIR, EMBED_LOCAL_URL, EMBED_TOKEN, QDRANT_URL, RERANK_URL (default
http://127.0.0.1:8461), LLM_ENDPOINT (to read llama-swap's running models).
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
import urllib.request
from collections import defaultdict

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import recall as R            # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from rerank import query_sets                          # noqa: E402
from run import private, retried, save                 # noqa: E402

URL = os.environ.get("RERANK_URL", "http://127.0.0.1:8461")
TOKEN = os.environ.get("EMBED_TOKEN", "")


def running() -> list[str]:
    swap = os.environ["LLM_ENDPOINT"].rsplit("/v1", 1)[0]
    with urllib.request.urlopen(f"{swap}/running", timeout=5) as r:
        return [f"{m['model']}:{m['state']}" for m in json.load(r)["running"]]


async def candidates(conn, q: str) -> list[dict]:
    vec = await retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"), TOKEN, q)
    hits = await retried(R.search, os.environ["QDRANT_URL"], os.environ.get("QDRANT_API_KEY", ""), vec,
                         None, None, None)        # the tailnet drops a connection now and then
    return await R.group(conn, hits, "conversation")


async def one(conn, q: str, wanted: set[int], timeout: float) -> dict:
    groups = await candidates(conn, q)
    t0 = time.monotonic()
    out, how = await R.rerank(URL, TOKEN, q, groups, timeout)
    first = lambda gs: next((k + 1 for k, g in enumerate(gs) if g["conversation"] in wanted), None)  # noqa: E731
    return {"before": first(groups), "after": first(out), "outcome": how, "seconds": round(time.monotonic() - t0, 2)}


def summary(rows: list[dict]) -> dict:
    secs = sorted(r["seconds"] for r in rows)
    out = {"n": len(rows), "p50": secs[len(secs) // 2] if secs else None,
           "p90": secs[int(len(secs) * 0.9)] if secs else None, "max": secs[-1] if secs else None,
           "outcomes": dict(sorted({o: sum(r["outcome"] == o for r in rows) for o in {r["outcome"] for r in rows}}
                                   .items()))}
    if rows and "before" in rows[0]:
        r4 = lambda k: round(sum(1 for r in rows if r[k] and r[k] <= R.RESULTS) / len(rows), 3)   # noqa: E731
        mrr = lambda k: round(sum(1 / r[k] for r in rows if r[k]) / len(rows), 3)                 # noqa: E731
        out |= {"r@4_before": r4("before"), "r@4_after": r4("after"), "mrr_before": mrr("before"),
                "mrr_after": mrr("after")}
    return out


async def main(mode: str) -> None:
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        _, sets = await query_sets(conn)
        sample = [s for s in sets if s[0] == "real"] + [s for s in sets if s[0] != "real"][::25][:10]
        result: dict = {"mode": mode, "models_running_before": running()}
        if mode == "quality":
            rows = defaultdict(list)
            for k in range(0, len(sets), 2):                       # two at once: the service's own limit
                for (name, *_), r in zip(sets[k:k + 2], await asyncio.gather(
                        *(one(conn, q, w, 25) for _, q, w, _ in sets[k:k + 2]))):
                    rows[name].append(r)
            result["sets"] = {n: summary(rs) for n, rs in rows.items()}
            result["real_ranks"] = [(r["before"], r["after"]) for r in rows["real"]]
        elif mode == "load":
            result["levels"] = {}
            for level in (1, 2, 4):
                rows = []
                for k in range(0, len(sample), level):
                    rows += await asyncio.gather(*(one(conn, q, w, 25) for _, q, w, _ in sample[k:k + level]))
                result["levels"][level] = summary(rows)
        elif mode in ("timeout", "unavailable"):
            budget = 2 if mode == "timeout" else 25
            result["summary"] = summary([await one(conn, q, w, budget) for _, q, w, _ in sample])
        result["models_running_after"] = running()
    save(f"integration_{mode}.json", result)
    print(json.dumps(result))


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("quality", "load", "timeout", "unavailable"):
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1]))
