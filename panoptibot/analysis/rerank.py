"""Contextual reranking for /recall, GPU-host side (experimental; off unless the bot sets RECALL_RERANK=1).

The local model reads each of the top candidates, shown as its title and the passages around its best hits, and
says how well it matches what the admin is looking for (experiments/recall_eval/rerank.py measured it). This side
only answers when the model is already loaded in llama-swap: it never makes a model load for a query. It declines
at once when other work is already using the model (vLLM's own request counts, read from the backend port, which
cannot trigger a load either), and it gives up after a time budget. The bot keeps its own order whenever this fails, so /recall works without it.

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
    rows = await (await conn.execute(
        "SELECT m.id, m.created_at, u.display_name, m.content FROM v_messages m"
        " JOIN v_members u ON u.id = m.author_id"
        " JOIN analysis.assignments a ON a.message_id = m.id AND a.conversation_id = %s ORDER BY m.id", (cid,))).fetchall()
    title = (await (await conn.execute(
        "SELECT CASE WHEN text_stale THEN NULL ELSE title END FROM analysis.conversations WHERE id = %s",
        (cid,))).fetchone() or [None])[0]
    pos = {r[0]: k for k, r in enumerate(rows)}
    shown = sorted({j for mid in best[:2] if mid in pos
                    for j in range(pos[mid] - AROUND, pos[mid] + AROUND + 1) if 0 <= j < len(rows)})
    text = "\n".join(f"{rows[j][2]}: {(rows[j][3] or '[attachment]')[:TEXT_MAX]}" for j in shown[:40])
    return (str(rows[0][1].date()) if rows else "?", f', titled "{title}"' if title else "", text)


async def marks(db_url: str, endpoint: str, model: str, query: str, candidates: list[dict]) -> list[int]:
    """0 to 3 per candidate ({"conversation": id, "hits": [message ids, best first]}), in the order given. A failed
    judgement counts as 0."""
    async with await psycopg.AsyncConnection.connect(db_url) as conn, LLM(endpoint, model, concurrency=CONCURRENCY,
                                                                          timeout=60) as llm:
        shown = [await passages(conn, int(c["conversation"]), [int(m) for m in c["hits"]])
                 for c in candidates[:CANDIDATES]]

        async def one(date: str, title: str, text: str) -> int:
            if not text:
                return 0
            out = await llm.json(JUDGE.format(query=query, date=date, title=title, passages=text), JUDGE_SCHEMA,
                                 think=False, max_tokens=50)
            return out["match"] if isinstance(out, dict) and isinstance(out.get("match"), int) else 0
        return list(await asyncio.gather(*(one(*s) for s in shown)))


def handle(body: dict, env: dict, slots) -> tuple[int, dict]:
    """The /rerank request: (status, reply). 503 when the model is not loaded, when other work is using it, or when
    this service already has its two requests; 504 when the budget runs out. The bot falls back to its own order on
    anything but 200."""
    global _active
    t0 = time.monotonic()
    if not model_ready(env["swap_url"], env["model"]):
        return 503, {"error": "model not loaded"}
    if env.get("metrics_url") and others_busy(model_load(env["metrics_url"]), _active):
        return 503, {"error": "model busy"}
    if not slots.acquire(blocking=False):
        return 503, {"error": "busy"}
    with _active_lock:
        _active += 1
    try:
        query = str(body["query"])[:2000]
        cands = [c for c in body["candidates"] if isinstance(c, dict)][:CANDIDATES]
        out = asyncio.run(asyncio.wait_for(marks(env["db_url"], env["endpoint"], env["model"], query, cands),
                                           env["budget"]))
        return 200, {"marks": out, "seconds": round(time.monotonic() - t0, 2), "model": env["model"]}
    except (KeyError, TypeError, ValueError):
        return 400, {"error": "expected {\"query\": text, \"candidates\": [{\"conversation\", \"hits\"}]}"}
    except asyncio.TimeoutError:
        return 504, {"error": "budget exceeded"}
    finally:
        with _active_lock:
            _active -= 1
        slots.release()
