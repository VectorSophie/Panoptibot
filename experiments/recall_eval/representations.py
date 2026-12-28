"""Where does Recall fail, and which retrieval unit would help? (bounded experiment, CPU only)

Uses the message vectors already in Qdrant (production's document embeddings) and builds larger retrieval units by
mean-pooling them, so every representation shares one embedding model and costs no GPU:

  msg     each message (production: the best message decides a conversation's rank)
  win     sliding windows of WIN consecutive messages of a conversation (stride WIN/2)
  reply   a message with its reply ancestors (up to 3) and its direct replies
  sub     level-1 subtopics
  conv    whole conversations
  hier    each conversation's best score over msg, win and sub, after normalising each to rank percentiles

Pooling vectors approximates embedding the unit's text; it cannot capture what only the joined text says. If a
pooled unit already helps, embedding real windows (GPU) is the next, more expensive step.

  trace   for the admins' real queries (real_queries.json): ranks and similarities of the wanted conversations
          under each unit, whether they were in production's 100-hit candidate pool, and the similarity
          distribution around them: is the failure candidate recall, representation, ranking or presentation?
  bench   recall@4 and MRR per unit on the synthetic benchmark (queries.json), by query kind: regressions too

Prints numbers only. Env: ANALYSIS_ENV_FILE, RECALL_EVAL_DIR, EMBED_LOCAL_URL, EMBED_TOKEN.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections import defaultdict

import numpy as np
import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import recall as R      # noqa: E402
from panoptibot.analysis import vectors as V     # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from run import private, retried, save, wanted_ids   # noqa: E402

WIN = 8
K = 4
UNITS = ("msg", "win", "reply", "sub", "conv", "hier")


async def load(conn):
    rows = await (await conn.execute(
        "SELECT a.message_id, a.conversation_id, m.reply_to_id,"
        " (SELECT sm.subtopic_id FROM analysis.subtopic_members sm JOIN analysis.subtopics s ON s.id = sm.subtopic_id"
        "  WHERE sm.message_id = a.message_id AND s.level = 1 LIMIT 1)"
        " FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
        " JOIN analysis.conversations c ON c.id = a.conversation_id AND c.status = 'active' ORDER BY a.message_id"
    )).fetchall()
    return rows


def fetch_vectors(ids: list[int]) -> dict[int, np.ndarray]:
    out = {}
    for k in range(0, len(ids), 500):
        for i, v in V.vectors_of(os.environ["QDRANT_URL"], os.environ.get("QDRANT_API_KEY", ""), ids[k:k + 500]).items():
            out[int(i)] = np.asarray(v, dtype=np.float32)
    return out


def build(rows, vecs):
    """Unit matrices: name -> (matrix of normalised pooled vectors, conversation of each unit)."""
    ids = [r[0] for r in rows if r[0] in vecs]
    conv = {r[0]: r[1] for r in rows}
    parent = {r[0]: r[2] for r in rows}
    sub = {r[0]: r[3] for r in rows}
    children = defaultdict(list)
    for m, p in parent.items():
        if p in conv:
            children[p].append(m)
    by_conv = defaultdict(list)
    for m in ids:
        by_conv[conv[m]].append(m)

    def pooled(groups):
        mats, owners = [], []
        for owner, members in groups:
            v = np.sum([vecs[m] for m in members], axis=0)
            mats.append(v / (np.linalg.norm(v) or 1))
            owners.append(owner)
        return np.stack(mats), np.array(owners)

    units = {"msg": pooled((conv[m], [m]) for m in ids)}
    wins = []
    for c, ms in by_conv.items():
        for s in range(0, max(len(ms) - WIN, 0) + 1, WIN // 2):
            wins.append((c, ms[s:s + WIN]))
    units["win"] = pooled(wins)
    replies = []
    for m in ids:
        chain, p = [m], parent.get(m)
        while p in vecs and len(chain) < 4:
            chain.append(p)
            p = parent.get(p)
        group = chain + [x for x in children.get(m, []) if x in vecs]
        if len(group) > 1:
            replies.append((conv[m], group))
    units["reply"] = pooled(replies) if replies else units["msg"]
    subs = defaultdict(list)
    for m in ids:
        if sub.get(m):
            subs[sub[m]].append(m)
    units["sub"] = pooled((conv[ms[0]], ms) for ms in subs.values())
    units["conv"] = pooled(by_conv.items())
    return units


def conversation_ranking(scores: np.ndarray, owners: np.ndarray) -> tuple[list[int], dict[int, float]]:
    best: dict[int, float] = {}
    for s, c in zip(scores.tolist(), owners.tolist()):
        if s > best.get(c, -9):
            best[c] = s
    return sorted(best, key=lambda c: -best[c]), best


def rank_all(qv: np.ndarray, units) -> dict[str, list[int]]:
    out, pct = {}, {}
    for name, (mat, owners) in units.items():
        order, best = conversation_ranking(mat @ qv, owners)
        out[name] = order
        pct[name] = {c: 1 - k / len(order) for k, c in enumerate(order)}
    convs = set(out["msg"])
    hier = {c: max(pct[n].get(c, 0) for n in ("msg", "win", "sub")) for c in convs}
    out["hier"] = sorted(convs, key=lambda c: -hier[c])
    return out


async def embed(q: str) -> np.ndarray:
    v = np.asarray(await retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"),
                                 os.environ.get("EMBED_TOKEN", ""), q), dtype=np.float32)
    return v / np.linalg.norm(v)


async def main(cmd: str) -> None:
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        rows = await load(conn)
    vecs = fetch_vectors([r[0] for r in rows])
    units = build(rows, vecs)
    conv_of = {r[0]: r[1] for r in rows}
    print("units", {n: len(u[1]) for n, u in units.items()}, "messages with vectors", len(vecs))
    cache_path = private("query_vectors.json")
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}

    async def qvec(q: str) -> np.ndarray:
        if q not in cache:
            cache[q] = (await embed(q)).tolist()
        return np.asarray(cache[q], dtype=np.float32)

    if cmd == "trace":
        msg_mat, msg_owner = units["msg"]
        msg_ids = [r[0] for r in rows if r[0] in vecs]
        idx = {m: i for i, m in enumerate(msg_ids)}
        for r in json.loads(private("real_queries.json").read_text()):
            qv = await qvec(r["query"])
            targets = {conv_of[m] for m in wanted_ids(r["wanted"]) if m in conv_of}
            sims = msg_mat @ qv
            order = np.argsort(-sims)
            pos = {int(msg_ids[i]): k + 1 for k, i in enumerate(order)}
            ranks = rank_all(qv, units)
            print(f"query {r['id']} ({r['verdict']}): wanted conversations in graph {len(targets)}")
            print(f"  message similarity: rank1 {sims[order[0]]:.3f} rank4 {sims[order[3]]:.3f} rank100 "
                  f"{sims[order[99]]:.3f} median {np.median(sims):.3f}")
            for t in sorted(targets):
                tm = [m for m in msg_ids if conv_of[m] == t]
                best = min(pos[m] for m in tm)
                wanted_msg = [pos[m] for m in wanted_ids(r["wanted"]) if conv_of.get(m) == t]
                print(f"  target ({len(tm)} messages): best message rank {best} (in production's 100-hit pool: "
                      f"{best <= R.SEARCH_LIMIT}), best similarity {max(sims[idx[m]] for m in tm):.3f}, "
                      f"the linked message's rank {wanted_msg}, "
                      f"in the pool: {sum(1 for m in tm if pos[m] <= R.SEARCH_LIMIT)} messages")
                print("   conversation rank by unit: " + ", ".join(
                    f"{u} {ranks[u].index(t) + 1 if t in ranks[u] else None}" for u in UNITS))
    elif cmd == "bench":
        q = json.loads(private("queries.json").read_text())
        hits = {u: defaultdict(list) for u in UNITS}
        for it in q["items"]:
            for kind, query in it["queries"].items():
                if kind == "gist" and it["gist_leaks"]:
                    continue
                ranks = rank_all(await qvec(query), units)
                for u in UNITS:
                    r = ranks[u].index(it["conversation"]) + 1 if it["conversation"] in ranks[u] else None
                    for k in (kind, "all"):
                        hits[u][k].append(r)
        for u in UNITS:
            print(u, " ".join(f"{k}: r@{K} {sum(1 for x in v if x and x <= K) / len(v):.3f} mrr "
                              f"{sum(1 / x for x in v if x) / len(v):.3f}" for k, v in sorted(hits[u].items())))
    save("query_vectors.json", cache)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "trace"))
