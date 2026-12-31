"""Contextual reranking for /recall, GPU-host side (off unless the bot sets RECALL_RERANK=1).

Two stages, each shown a candidate as its title and the passages around its best hits:
- gte (gte-multilingual-reranker-base, a small cross-encoder), when RERANK_GTE_DIR names its weights, orders up to
  100 candidates on the CPU. It loads on the first query and the service unloads it when idle. It runs on the CPU
  because every GPU here is reserved through gpuq, and a service holding GPU memory outside it would bypass that.
- The local model then marks gte's top 30, 0 to 3 (experiments/recall_eval/rerank.py measured it), only when it is
  already loaded in llama-swap (a query never makes a model load), when other work is not already using it (vLLM's
  own request counts, read from the backend port, which cannot trigger a load either) and when enough of the time
  budget is left. Otherwise gte's order is the answer.
Without gte the model stage alone runs, as before. The bot keeps its own order whenever this fails, so /recall
works without it (experiments/recall_eval/small_rerank.py measured both stages).

Passages are read here from v_messages through the analysis role; only conversation and message ids cross the
network. Nothing is logged but counts and timings.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import urllib.request

import psycopg

from panoptibot.analysis.llm import LLM

CANDIDATES = 30               # stage 1 pushed the admins' missed incident to rank 24
AROUND = 4
TEXT_MAX = 200
CONCURRENCY = 4              # per request; at most 2 requests at once stays under llama-swap's 10 per model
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


GTE_POOL = 100                # gte reads this many; its best CANDIDATES go on to the model
GTE_REVISION = "9ba3cad4568fc0c9299265c963d1eb11df23840d"   # Alibaba-NLP/gte-multilingual-reranker-base, Apache-2.0
GTE_MAX_TOKENS = 1024
GTE_BATCH = 16
MODEL_MIN_SECONDS = 6         # the model stage is skipped when less of the budget is left (it took 4.3 s idle)
_gte: dict = {"model": None, "tok": None, "used": 0.0}
_gte_lock = threading.Lock()  # one query at a time: gte uses all of the service's CPU threads

BUSY_OTHERS = 4               # requests from other work (the nightly run, other users) at which a query declines
_active = 0                   # rerank requests in flight here; each runs up to CONCURRENCY model requests
_active_lock = threading.Lock()


def model_ready(swap_url: str, model: str) -> bool:
    """True when llama-swap reports the model loaded and ready (asking does not load it)."""
    try:
        with urllib.request.urlopen(f"{swap_url.rstrip('/')}/running", timeout=3) as r:
            running = json.load(r).get("running", [])
    except (OSError, ValueError):
        return False
    return any(m.get("model") == model and m.get("state") == "ready" for m in running)


def model_load(metrics_url: str) -> tuple[float, float] | None:
    """(running, waiting) requests from vLLM's /metrics on the backend port, or None when it cannot be read (not
    loaded, or no metrics there). Reading it never loads a model: llama-swap is not in the way."""
    try:
        with urllib.request.urlopen(metrics_url, timeout=2) as r:
            text = r.read().decode()
    except (OSError, ValueError):
        return None
    total = lambda name: sum(float(x) for x in re.findall(rf"^vllm:{name}(?:{{[^}}]*}})? ([0-9.e+]+)$", text, re.M))
    return total("num_requests_running"), total("num_requests_waiting")


def others_busy(load: tuple[float, float] | None, own_requests: int) -> bool:
    """True when work other than these rerank requests is queued or running on the model."""
    if load is None:
        return False          # unknown: go ahead, the budget still bounds the wait
    running, waiting = load
    return waiting > 0 or running - own_requests * CONCURRENCY >= BUSY_OTHERS


async def passages(conn: psycopg.AsyncConnection, cid: int, best: list[int]) -> tuple[str, str, str]:
    """(date, title clause, passages) for one conversation, read through the views."""
    return (await passages_many(conn, [(cid, best)]))[0]


async def passages_many(conn: psycopg.AsyncConnection, cands: list[tuple[int, list[int]]]) -> list[tuple[str, str, str]]:
    """(date, title clause, passages) per (conversation, message ids best first), in one round trip: only each
    conversation's first message (for its date) and the messages within AROUND of its two best hits travel."""
    cids = [c for c, _ in cands]
    hits = [(k, c, m) for k, (c, best) in enumerate(cands) for m in best[:2]]
    rows = await (await conn.execute(
        "WITH m AS (SELECT a.conversation_id AS c, m.id, m.created_at, u.display_name, m.content,"
        " row_number() OVER (PARTITION BY a.conversation_id ORDER BY m.id) AS rn"
        " FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id JOIN v_members u ON u.id = m.author_id"
        " WHERE a.conversation_id = ANY(%s)),"
        " h AS (SELECT p.k, m.c, m.rn FROM unnest(%s::int[], %s::bigint[], %s::bigint[]) AS p(k, c, id)"
        " JOIN m ON m.c = p.c AND m.id = p.id)"
        " SELECT -1 AS k, c, id, created_at, NULL, NULL FROM m WHERE rn = 1"
        " UNION ALL SELECT DISTINCT h.k, m.c, m.id, m.created_at, m.display_name, m.content"
        " FROM h JOIN m ON m.c = h.c AND abs(h.rn - m.rn) <= %s ORDER BY 1, 3",
        (cids, [k for k, _, _ in hits], [c for _, c, _ in hits], [m for _, _, m in hits], AROUND))).fetchall()
    titles = dict(await (await conn.execute(
        "SELECT id, CASE WHEN text_stale THEN NULL ELSE title END FROM analysis.conversations WHERE id = ANY(%s)",
        (cids,))).fetchall())
    first, lines = {}, {}
    for k, c, _id, at, who, text in rows:
        if k < 0:
            first[c] = at
        else:
            lines.setdefault(k, []).append(f"{who}: {(text or '[attachment]')[:TEXT_MAX]}")
    return [(str(first[c].date()) if c in first else "?", f', titled "{titles[c]}"' if titles.get(c) else "",
             "\n".join(lines.get(k, [])[:40])) for k, c in enumerate(cids)]


async def judge(endpoint: str, model: str, query: str, shown: list[tuple[str, str, str]]) -> list[int]:
    """0 to 3 per (date, title clause, passages), in the order given. A failed judgement counts as 0."""
    async with LLM(endpoint, model, concurrency=CONCURRENCY, timeout=60) as llm:
        async def one(date: str, title: str, text: str) -> int:
            if not text:
                return 0
            out = await llm.json(JUDGE.format(query=query, date=date, title=title, passages=text), JUDGE_SCHEMA,
                                 think=False, max_tokens=50)
            return out["match"] if isinstance(out, dict) and isinstance(out.get("match"), int) else 0
        return list(await asyncio.gather(*(one(*s) for s in shown)))


async def marks(db_url: str, endpoint: str, model: str, query: str, candidates: list[dict]) -> list[int]:
    """0 to 3 per candidate ({"conversation": id, "hits": [message ids, best first]}), in the order given."""
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        shown = await passages_many(conn, [(int(c["conversation"]), [int(m) for m in c["hits"]])
                                           for c in candidates[:CANDIDATES]])
    return await judge(endpoint, model, query, shown)


def gte_scores(path: str, query: str, docs: list[str]) -> list[float]:
    """gte's relevance logit per document (higher is better), on the CPU. Loads the weights on first use."""
    with _gte_lock:          # the imports too: two threads importing transformers at once fail (measured)
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        if _gte["model"] is None:
            _gte["tok"] = AutoTokenizer.from_pretrained(path)
            _gte["model"] = AutoModelForSequenceClassification.from_pretrained(path, dtype=torch.float32).eval()
        out = [0.0] * len(docs)
        by_length = sorted(range(len(docs)), key=lambda i: len(docs[i]))      # less padding per batch
        with torch.inference_mode():
            for k in range(0, len(docs), GTE_BATCH):
                idx = by_length[k:k + GTE_BATCH]
                enc = _gte["tok"]([query] * len(idx), [docs[i] for i in idx], padding=True,
                                  truncation="only_second", max_length=GTE_MAX_TOKENS, return_tensors="pt")
                for i, v in zip(idx, _gte["model"](**enc).logits.view(-1).float().tolist()):
                    out[i] = v
        _gte["used"] = time.monotonic()
        return out


def gte_unload_idle(idle_seconds: float) -> None:
    with _gte_lock:
        if _gte["model"] is not None and time.monotonic() - _gte["used"] > idle_seconds:
            _gte["model"] = _gte["tok"] = None


async def rank(env: dict, query: str, cands: list[dict], use_model: bool, deadline: float) -> tuple[list[int], str]:
    """(candidate indices best first, stages run). gte orders all of them when configured; the model then marks
    gte's top CANDIDATES when `use_model` and the budget allows, ties keeping gte's order. A gte failure leaves the
    bot's order for the model stage. Raises LookupError when no stage could run."""
    async with await psycopg.AsyncConnection.connect(env["db_url"]) as conn:
        shown = await passages_many(conn, [(int(c["conversation"]), [int(m) for m in c["hits"]]) for c in cands])
    order, stages = list(range(len(cands))), []
    if env.get("gte_dir"):
        docs = [f"From {d}{t}.\n{x}" for d, t, x in shown]
        try:
            scores = await asyncio.to_thread(gte_scores, env["gte_dir"], query, docs)
            order.sort(key=lambda i: -scores[i] if shown[i][2] else float("inf"))
            stages.append("gte")
        except Exception:        # noqa: BLE001  any gte failure: the model stage or the bot's own order
            pass
    left = deadline - time.monotonic()
    if use_model and left >= MODEL_MIN_SECONDS:
        head = order[:CANDIDATES]
        try:
            got = await asyncio.wait_for(judge(env["endpoint"], env["model"], query, [shown[i] for i in head]),
                                         left - 1 if stages else left)
            mark = dict(zip(head, got))
            order = sorted(head, key=lambda i: -mark[i]) + order[CANDIDATES:]      # sorted is stable
            stages.append("model")
        except asyncio.TimeoutError:
            if not stages:
                raise
    if not stages:
        raise LookupError
    return order, "+".join(stages)


def handle(body: dict, env: dict, slots) -> tuple[int, dict]:
    """The /rerank request: (status, reply), the reply {"order": candidate indices best first, "stages": "gte",
    "gte+model" or "model", "seconds"}. Without gte: 503 when the model is not loaded or other work is using it.
    503 when this service already has its two requests; 504 when the budget runs out. The bot falls back to its own
    order on anything but 200."""
    global _active
    t0 = time.monotonic()
    use_model = model_ready(env["swap_url"], env["model"])
    if use_model and env.get("metrics_url") and others_busy(model_load(env["metrics_url"]), _active):
        use_model = False
        if not env.get("gte_dir"):
            return 503, {"error": "model busy"}
    if not use_model and not env.get("gte_dir"):
        return 503, {"error": "model not loaded"}
    if not slots.acquire(blocking=False):
        return 503, {"error": "busy"}
    with _active_lock:
        _active += 1
    try:
        query = str(body["query"])[:2000]
        cands = [c for c in body["candidates"] if isinstance(c, dict)][:GTE_POOL if env.get("gte_dir") else CANDIDATES]
        order, stages = asyncio.run(asyncio.wait_for(rank(env, query, cands, use_model, t0 + env["budget"]),
                                                     env["budget"]))
        return 200, {"order": order, "stages": stages, "seconds": round(time.monotonic() - t0, 2)}
    except (KeyError, TypeError, ValueError):
        return 400, {"error": "expected {\"query\": text, \"candidates\": [{\"conversation\", \"hits\"}]}"}
    except asyncio.TimeoutError:
        return 504, {"error": "budget exceeded"}
    except LookupError:
        return 503, {"error": "model not loaded"}
    finally:
        with _active_lock:
            _active -= 1
        slots.release()
