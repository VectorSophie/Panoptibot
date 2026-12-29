"""Contextual reranking of Recall's candidates (bounded experiment, needs the local model).

The trace (representations.py) found the admins' missed query had both wanted conversations in production's
candidate pool, at conversation ranks 15 and 16, with message similarities within 0.05 of the top four: a ranking
failure, not candidate recall. Pooled message vectors made things worse on the benchmark. This asks the local model
to read each of production's top CANDIDATES conversations, shown as its title and the passages around its best
hits, and to say how well it matches what the person is looking for, which may be something said, something
discussed, or something that happened across several messages.

  events  writes EVENTS synthetic event-level queries (private events.json): for sampled conversations, the local
          model describes something that happened in them without their words, the way someone half-remembering
          an incident would ("someone getting progressively angrier"); labelled synthetic
  score   production order against reranked order on: the admins' real queries, a stratified subset of the
          synthetic benchmark (regressions), and the event-level queries. Prints numbers only.

Env: ANALYSIS_ENV_FILE, RECALL_EVAL_DIR, EMBED_LOCAL_URL, EMBED_TOKEN, LLM_ENDPOINT, LLM_MODEL.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import sys
from collections import defaultdict

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import recall as R            # noqa: E402
from panoptibot.analysis.llm import LLM                # noqa: E402
from panoptibot.analysis.pipeline import MSG_SQL, _msg  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from run import by_conversation, private, retried, save, wanted_ids   # noqa: E402

SEED = 20261228
CANDIDATES = 20
PER_KIND = 40
EVENTS = 60
AROUND = 4
TEXT_MAX = 200

JUDGE_SCHEMA = {"type": "object", "properties": {"match": {"type": "integer", "minimum": 0, "maximum": 3}},
                "required": ["match"]}
JUDGE = """Someone is searching a friend group's chat history for something they half-remember. It may be something
a person said, something people discussed, or something that happened across several messages that no single
message describes.

What they typed: {query}

A candidate conversation from {date}{title}. Passages from it:
{passages}

How well does this conversation match what they are looking for? 0 = not at all, 1 = loosely related,
2 = probably it, 3 = clearly it."""
EVENT_SCHEMA = {"type": "object", "properties": {"query": {"type": "string", "maxLength": 160}}, "required": ["query"]}
EVENT = """Below is a conversation from a friend group's chat. Describe, in 5 to 12 words, something that HAPPENED in it
(not a topic, not a quote) the way a member who half-remembers it might search for it later, for example "someone
getting progressively angrier", "an argument that started as a joke", "a prediction that aged terribly". Do not use
any word of four or more letters that appears in the conversation, and no names.

Conversation:
{lines}"""


def lines(ms, limit: int = 60) -> str:
    return "\n".join(f"{m.author_name}: {(m.text or '[attachment]')[:TEXT_MAX]}" for m in ms[:limit])


async def conv_messages(conn, cid: int):
    return [_msg(r) for r in await (await conn.execute(
        MSG_SQL + " WHERE m.id IN (SELECT message_id FROM analysis.assignments WHERE conversation_id = %s) ORDER BY m.id",
        (cid,))).fetchall()]


async def make_events() -> None:
    rng = random.Random(SEED)
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(os.environ["LLM_ENDPOINT"], os.environ.get("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=8) as llm:
        convs = [c for (c,) in await (await conn.execute(
            "SELECT a.conversation_id FROM analysis.assignments a JOIN analysis.conversations c ON c.id = a.conversation_id"
            " WHERE c.status = 'active' GROUP BY 1 HAVING count(*) BETWEEN 20 AND 400 ORDER BY 1")).fetchall()]
        picked = rng.sample(convs, min(EVENTS, len(convs)))

        async def one(cid: int):
            ms = await conv_messages(conn, cid)
            out = await llm.json(EVENT.format(lines=lines(ms, 80)), EVENT_SCHEMA, think=True, max_tokens=3000)
            words = {w.lower() for m in ms for w in (m.text or "").split() if len(w) >= 4}
            q = out.get("query", "") if isinstance(out, dict) else ""
            leak = any(w.lower().strip(".,!?\"'") in words for w in q.split() if len(w) >= 4)
            return {"conversation": cid, "query": q, "leak": leak, "synthetic": True}
        items = [x for x in await asyncio.gather(*map(one, picked)) if x["query"]]
    save("events.json", {"seed": SEED, "items": items})
    print("event queries", len(items), "leaky", sum(x["leak"] for x in items))


async def query_sets(conn) -> tuple[dict, list[tuple[str, str, set[int], str]]]:
    """(message -> active conversation, [(set, query, wanted conversations, asked date)]): the admins' real
    queries, a seeded stratified subset of the synthetic benchmark, and the event-level queries without leaks."""
    rng = random.Random(SEED)
    sets: list[tuple[str, str, set[int], str]] = []
    conv_of = dict(await (await conn.execute(
        "SELECT a.message_id, a.conversation_id FROM analysis.assignments a"
        " JOIN analysis.conversations c ON c.id = a.conversation_id AND c.status = 'active'")).fetchall())
    for r in json.loads(private("real_queries.json").read_text()):
        sets.append(("real", r["query"], {conv_of[m] for m in wanted_ids(r["wanted"]) if m in conv_of}, r["asked"]))
    bench = json.loads(private("queries.json").read_text())
    by_kind = defaultdict(list)
    for it in bench["items"]:
        for kind, q in it["queries"].items():
            if not (kind == "gist" and it["gist_leaks"]):
                by_kind[kind].append((q, it["conversation"]))
    for kind, qs in sorted(by_kind.items()):
        for q, c in rng.sample(qs, min(PER_KIND, len(qs))):
            sets.append((kind, q, {c}, bench["made"][:10]))
    if private("events.json").exists():
        for it in json.loads(private("events.json").read_text())["items"]:
            if not it["leak"]:
                sets.append(("event", it["query"], {it["conversation"]}, ""))
    return conv_of, sets


async def score() -> None:
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(os.environ["LLM_ENDPOINT"], os.environ.get("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=8) as llm:
        conv_of, sets = await query_sets(conn)
        titles = dict(await (await conn.execute(
            "SELECT id, CASE WHEN text_stale THEN NULL ELSE title END FROM analysis.conversations")).fetchall())

        async def one(name, q, wanted, _asked):
            vec = await retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"),
                                os.environ.get("EMBED_TOKEN", ""), q)
            hits = await retried(R.search, os.environ["QDRANT_URL"], os.environ.get("QDRANT_API_KEY", ""), vec,
                                 None, None, None)
            order = by_conversation(hits, conv_of)[:CANDIDATES]
            best = defaultdict(list)
            for mid, _ in hits:
                if conv_of.get(mid) in order and len(best[conv_of[mid]]) < 2:
                    best[conv_of[mid]].append(mid)

            async def judge(cid: int) -> int:
                ms = await conv_messages(conn, cid)
                pos = {m.id: k for k, m in enumerate(ms)}
                shown = sorted({j for mid in best[cid] if mid in pos
                                for j in range(pos[mid] - AROUND, pos[mid] + AROUND + 1) if 0 <= j < len(ms)})
                passages = lines([ms[j] for j in shown], 40)
                title = f', titled "{titles[cid]}"' if titles.get(cid) else ""
                out = await llm.json(JUDGE.format(query=q, date=ms[0].at.date() if ms else "?", title=title,
                                                  passages=passages), JUDGE_SCHEMA, think=False, max_tokens=50)
                return out["match"] if isinstance(out, dict) and isinstance(out.get("match"), int) else 0
            marks = await asyncio.gather(*map(judge, order))
            reranked = [c for _, _, c in sorted(zip([-m for m in marks], range(len(order)), order))]
            first = lambda r: next((k + 1 for k, c in enumerate(r) if c in wanted), None)   # noqa: E731
            return name, first(order), first(reranked)
        results = []
        for k in range(0, len(sets), 4):                    # 4 queries x 20 candidates in flight, under the cap of 10
            results += await asyncio.gather(*(one(*s) for s in sets[k:k + 4]))
    save("rerank_results.json", {"results": results, "usage": llm.usage.as_dict()})
    agg = defaultdict(list)
    for name, a, b in results:
        agg[name].append((a, b))
    for name, rs in agg.items():
        r4 = lambda i: sum(1 for x in rs if x[i] and x[i] <= R.RESULTS) / len(rs)   # noqa: E731
        mrr = lambda i: sum(1 / x[i] for x in rs if x[i]) / len(rs)                 # noqa: E731
        print(f"{name:9s} n={len(rs):3d} production r@4 {r4(0):.3f} mrr {mrr(0):.3f} | reranked r@4 {r4(1):.3f} "
              f"mrr {mrr(1):.3f}" + (f" | ranks {rs}" if name == "real" else ""))
    print("llm", llm.usage.as_dict())


if __name__ == "__main__":
    asyncio.run({"events": make_events, "score": score}[sys.argv[1] if len(sys.argv) > 1 else "score"]())
