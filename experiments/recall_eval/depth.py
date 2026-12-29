"""Candidate retrieval at depth, over growing slices of the archive (bounded; prints numbers only).

The admins' [removed] incident fell from the top 4 to rank 24 once stage 1 added older conversations. This asks
whether that is a retrieval problem (the right conversation is not among the candidates at all) or an ordering
problem (it is, but too low), and how both change as the archive grows.

For every query in rerank.py's sets (the admins' real queries, the benchmark subset, the event queries) the query is
embedded the production way and Qdrant is searched for HIT_LIMIT message hits, once per archive slice: the
messages since each cutoff date, so every slice contains the smaller ones. The slice comparison uses only queries
whose wanted conversations lie wholly inside the smallest slice, so queries and labels are identical across slices
and only the number of distractors grows.

Orderings of the candidate conversations, all cheap and available without a GPU:
  max      the production order: best single message hit, ties to more hits
  sum3     sum of the conversation's three best hit similarities
  rrf      reciprocal rank fusion over the conversation's message hits (k=60)
  bm25     BM25 over the conversation's visible text in the slice (no embedding at all)
  hybrid   reciprocal rank fusion of max and bm25 (k=60)
  mix      max and rrf interleaved (one from each in turn, no repeats): the head keeps the production order, which
           exact-quote queries need, and the window the generative reranker reads also holds what rrf finds

Writes depth.json to RECALL_EVAL_DIR. Env as integration.py.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import math
import os
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import recall as R            # noqa: E402
from panoptibot.analysis import vectors as V           # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from rerank import query_sets                          # noqa: E402
from run import retried, save                          # noqa: E402

DEPTHS = (4, 10, 20, 30, 50, 100)
HIT_LIMIT = 2000
CUTOFFS = ("2026-12-01", "2026-11-15", "2026-11-01", "2026-10-01", "2025-01-01")   # the last is everything indexed
K_RRF = 60
TOKEN = re.compile(r"\w\w+")
METHODS = ("max", "sum3", "rrf", "bm25", "hybrid", "mix")


class BM25:
    def __init__(self, docs: dict[int, Counter], k1: float = 1.2, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.len = {d: sum(c.values()) for d, c in docs.items()}
        self.avg = statistics.fmean(self.len.values()) if docs else 1.0
        self.post: dict[str, dict[int, int]] = defaultdict(dict)
        for d, c in docs.items():
            for t, n in c.items():
                self.post[t][d] = n
        self.n = len(docs)

    def rank(self, query: str) -> list[int]:
        score: Counter = Counter()
        for t in set(TOKEN.findall(query.lower())):
            post = self.post.get(t)
            if not post:
                continue
            idf = math.log(1 + (self.n - len(post) + 0.5) / (len(post) + 0.5))
            for d, tf in post.items():
                score[d] += idf * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * self.len[d] / self.avg))
        return [d for d, _ in score.most_common()]


def search(vec: list[float], since: datetime) -> list[tuple[int, float]]:
    body = {"vector": vec, "limit": HIT_LIMIT, "with_payload": False,
            "filter": {"must": [{"key": "t", "range": {"gte": int(since.timestamp())}}]}}
    return [(int(p["id"]), float(p["score"])) for p in V.qdrant(
        os.environ["QDRANT_URL"], os.environ.get("QDRANT_API_KEY", ""), "POST", "/points/search", body, timeout=60)["result"]]


def orders(hits: list[tuple[int, float]], conv_of: dict[int, int], visible: set[int]) -> dict[str, list[int]]:
    per: dict[int, list[float]] = defaultdict(list)
    rrf: Counter = Counter()
    for rank, (mid, s) in enumerate(hits, 1):
        c = conv_of.get(mid)
        if c is None or mid not in visible:
            continue
        per[c].append(s)
        rrf[c] += 1 / (K_RRF + rank)
    return {"max": sorted(per, key=lambda c: (-max(per[c]), -len(per[c]))),
            "sum3": sorted(per, key=lambda c: -sum(sorted(per[c], reverse=True)[:3])),
            "rrf": [c for c, _ in rrf.most_common()]}


def fuse(*lists: list[int]) -> list[int]:
    score: Counter = Counter()
    for lst in lists:
        for rank, c in enumerate(lst[:1000], 1):
            score[c] += 1 / (K_RRF + rank)
    return [c for c, _ in score.most_common()]


def interleave(a: list[int], b: list[int]) -> list[int]:
    out, seen = [], set()
    for pair in itertools.zip_longest(a, b):
        for c in pair:
            if c is not None and c not in seen:
                seen.add(c)
                out.append(c)
    return out


def first(order: list[int], wanted: set[int]) -> int | None:
    return next((k for k, c in enumerate(order, 1) if c in wanted), None)


def table(ranks: list[int | None]) -> dict:
    n = len(ranks)
    out = {f"r@{d}": round(sum(1 for r in ranks if r and r <= d) / n, 3) for d in DEPTHS} if n else {}
    found = sorted(r for r in ranks if r)
    return out | {"n": n, "median_rank": found[len(found) // 2] if found else None,
                  "missing_beyond_hits": sum(1 for r in ranks if r is None)}


async def main() -> None:
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        conv_of, sets = await query_sets(conn)
        visible: set[int] = set()
        tokens: dict[int, list[tuple[datetime, Counter]]] = defaultdict(list)
        cur = await conn.execute(
            "SELECT m.id, a.conversation_id, m.created_at, COALESCE(m.content, '') FROM v_messages m"
            " JOIN analysis.assignments a ON a.message_id = m.id"
            " JOIN analysis.conversations c ON c.id = a.conversation_id AND c.status = 'active'")
        async for mid, cid, at, text in cur:
            visible.add(mid)
            tokens[cid].append((at, Counter(TOKEN.findall(text.lower()))))
        start = {c: min(at for at, _ in ms) for c, ms in tokens.items()}
        cutoffs = [datetime.fromisoformat(c).replace(tzinfo=UTC) for c in CUTOFFS]
        slices = {}
        for name, since in zip(CUTOFFS, cutoffs):
            docs = {}
            for c, ms in tokens.items():
                kept = [t for at, t in ms if at >= since]
                if kept:
                    docs[c] = sum(kept, Counter())
            count = V.qdrant(os.environ["QDRANT_URL"], os.environ.get("QDRANT_API_KEY", ""), "POST", "/points/count",
                             {"exact": True, "filter": {"must": [{"key": "t", "range": {"gte": int(since.timestamp())}}]}})
            slices[name] = {"since": since, "bm25": BM25(docs), "conversations": len(docs),
                            "vectors": count["result"]["count"]}
        inner = cutoffs[0]
        ranks: dict[str, dict[str, list]] = {s: defaultdict(list) for s in CUTOFFS}    # "kind|method" -> (inside, rank)
        for k, (kind, q, wanted, _) in enumerate(sets):
            if not wanted:
                continue
            vec = await retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"),
                                os.environ.get("EMBED_TOKEN", ""), q)
            inside = all(start.get(c, inner) >= inner for c in wanted)
            for name in CUTOFFS:
                sl = slices[name]
                if not inside and name != CUTOFFS[-1]:
                    continue
                hits = await retried(search, vec, sl["since"])
                o = orders(hits, conv_of, visible)
                o["bm25"] = sl["bm25"].rank(q)
                o["hybrid"] = fuse(o["max"], o["bm25"])
                o["mix"] = interleave(o["max"], o["rrf"])
                for m in METHODS:
                    ranks[name][f"{kind}|{m}"].append((inside, first(o[m], wanted)))
            if k % 20 == 0:
                print(f"{k}/{len(sets)}", file=sys.stderr)
        result = {"slices": {n: {"vectors": s["vectors"], "conversations": s["conversations"]} for n, s in slices.items()},
                  "hit_limit": HIT_LIMIT, "depths": DEPTHS, "growth": {}, "everything": {}}
        kinds = sorted({key.split("|")[0] for key in ranks[CUTOFFS[-1]]})
        got = lambda n, kind, m, only_inside: [r for i, r in ranks[n][f"{kind}|{m}"] if i or not only_inside]  # noqa: E731
        for m in METHODS:
            result["everything"][m] = {kind: table(got(CUTOFFS[-1], kind, m, False)) for kind in kinds}
            result["growth"][m] = {n: {kind: table(got(n, kind, m, True)) for kind in kinds if got(n, kind, m, True)}
                                   for n in CUTOFFS}
        result["per_query"] = {n: {key: [r for _, r in v] for key, v in ranks[n].items()} for n in CUTOFFS}
        result["real_ranks_by_slice"] = {n: {m: got(n, "real", m, False) for m in METHODS} for n in CUTOFFS}
    save("depth.json", result)
    print(json.dumps({"slices": result["slices"], "max": result["everything"]["max"],
                      "hybrid": result["everything"]["hybrid"]}))


if __name__ == "__main__":
    asyncio.run(main())
