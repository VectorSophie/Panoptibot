"""Independent audit (spec 2, sections 6.7 and 7): a second model, GLM-5.3 and not the one that assigned, reviews the
graph with the spike's coherence-judge protocol and prompt (experiments/disentangle/judge.py, rewritten here):

- coherence: conversations of AUDIT_MIN or more messages that are new or have grown by a quarter since their last
  audit (or since an admin marked them checked). The boundaries between consecutive coarse subtopics (or time
  thirds) are judged; a "separate" boundary makes the conversation `over_merged` and proposes a split. The judge
  sees the WINDOW messages before and from each boundary in order, with reply links (2026-12-28): shown only the
  two subtopics with the messages between them hidden, it called 235 of 397 boundaries separate, and 20 in context,
  where both presentations pass the controls (experiments/audit_probe);
- fragments: same-channel `continues` relations whose gap is under FRAGMENT_GAP. If the judge sees one continuing
  exchange, it proposes a merge.

Audits write `analysis.audits` rows and proposed corrections only. Nothing changes until an admin accepts.
Reasons are kept 30 days and forgotten with their messages, like assignment reasons. Counts only in the output.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter
from datetime import timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from panoptibot.analysis.assign import JsonModel, Msg
from panoptibot.analysis.pipeline import MSG_SQL, _msg

AUDIT_MIN = 150          # the roadmap's operational starting point, not a definition of coherence
GROWTH = 1.25
SEG = 8
FRAGMENT_GAP = timedelta(hours=6)
BATCH = 8
REASON_MAX = 160
MESSAGE_MAX = 1000

# Verbatim from the spike (judge.py), validated on IRC gold before use on Discord.
PROMPT = """You are given two excerpts from the same multi-user group chat. Excerpt B comes later than excerpt A; other unrelated messages may have been posted in between and are not shown.

Decide whether the two excerpts belong to ONE conversation (the same exchange continuing, even if it drifted to a new subtopic or paused) or to TWO SEPARATE conversations that merely happened in the same channel. Sharing a general theme or some of the same people is not enough for one conversation; there must be a continuing exchange.

# Excerpt A
{a}

# Excerpt B
{b}

Return JSON: {{"same_conversation": true/false, "relation": "continuation" | "subtopic_shift" | "separate", "reason": "one short sentence"}}"""
CONTIGUOUS_PROMPT = PROMPT.replace(
    "Excerpt B comes later than excerpt A; other unrelated messages may have been posted in between and are not "
    "shown.",
    "Excerpt B follows excerpt A directly: nothing was posted in between. Each message has a number; reply_to "
    "gives the number of the message it explicitly replies to, when it is shown.")
WINDOW = 16
SCHEMA = {"type": "object", "properties": {"same_conversation": {"type": "boolean"},
                                           "relation": {"type": "string", "enum": ["continuation", "subtopic_shift", "separate"]},
                                           "reason": {"type": "string"}}, "required": ["same_conversation", "relation", "reason"]}
PROMPT_SHA = hashlib.sha256((PROMPT + CONTIGUOUS_PROMPT + json.dumps(SCHEMA)).encode()).hexdigest()[:16]


def config(model: str) -> dict[str, Any]:
    return {"audit": {"model": model, "thinking": False, "prompt_sha": PROMPT_SHA, "min_size": AUDIT_MIN,
                      "coherence_presentation": "contiguous", "window": WINDOW,
                      "growth": GROWTH, "segment": SEG, "fragment_gap_hours": FRAGMENT_GAP.total_seconds() / 3600}}


def excerpt(ms: list[Msg]) -> str:
    return json.dumps([{"timestamp": m.at.strftime("%Y-%m-%dT%H:%M:%S"), "speaker": m.author_name,
                        "message": (m.text or ("[attachment]" if m.has_media else ""))[:MESSAGE_MAX]} for m in ms],
                      ensure_ascii=False, indent=1)


def contiguous(ms: list[Msg]) -> str:
    """Messages in order, numbered, with reply links by number (to messages shown)."""
    num = {m.id: k for k, m in enumerate(ms, 1)}
    return json.dumps([{"n": num[m.id], "timestamp": m.at.strftime("%Y-%m-%dT%H:%M:%S"), "speaker": m.author_name,
                        "reply_to": num.get(m.reply_to_id),
                        "message": (m.text or ("[attachment]" if m.has_media else ""))[:MESSAGE_MAX]} for m in ms],
                      ensure_ascii=False, indent=1)


def around(ms: list[Msg], cut: int) -> tuple[list[Msg], list[Msg]]:
    """The WINDOW messages of the conversation before message `cut` and the WINDOW from it."""
    k = next(i for i, m in enumerate(ms) if m.id == cut)
    return ms[max(0, k - WINDOW):k], ms[k:k + WINDOW]


def boundaries(ids: list[int], groups: list[list[int]]) -> list[tuple[list[int], list[int], list[int]]]:
    """(excerpt A, excerpt B, the messages a split would move) for each boundary between consecutive coarse
    subtopics of at least SEG members, or between time thirds when there are fewer than two such subtopics."""
    groups = sorted((sorted(g) for g in groups if len(g) >= SEG), key=lambda g: g[0])
    if len(groups) < 2:
        k = len(ids) // 3
        thirds = [ids[:k], ids[k:2 * k], ids[2 * k:]]
        return [(thirds[i][-SEG:], thirds[i + 1][:SEG], [m for t in thirds[i + 1:] for m in t]) for i in range(2)]
    out = []
    for g1, g2 in zip(groups, groups[1:]):
        a = [m for m in g1 if m < g2[0]][-SEG:] or g1[:SEG]
        out.append((a, g2[:SEG], g2))
    return out


async def _ask(model: JsonModel, a: list[Msg], b: list[Msg], in_context: bool = False) -> dict | None:
    prompt = (CONTIGUOUS_PROMPT.format(a=contiguous(a), b=contiguous(b)) if in_context
              else PROMPT.format(a=excerpt(a), b=excerpt(b)))
    for _ in range(3):
        out = await model.json(prompt, SCHEMA, think=False, max_tokens=400)
        if isinstance(out, dict) and isinstance(out.get("same_conversation"), bool) \
                and out.get("relation") in ("continuation", "subtopic_shift", "separate"):
            return out
    return None


async def _members(conn: psycopg.AsyncConnection, conv: int) -> list[Msg]:
    return [_msg(r) for r in await (await conn.execute(
        MSG_SQL + " WHERE m.id IN (SELECT message_id FROM analysis.assignments WHERE conversation_id = %s)"
        " ORDER BY m.id", (conv,))).fetchall()]


async def due_coherence(conn: psycopg.AsyncConnection) -> list[tuple[int, int]]:
    return [tuple(r) for r in await (await conn.execute(
        "SELECT c.id, n.size FROM analysis.conversations c"
        " JOIN (SELECT conversation_id, count(*) size FROM analysis.assignments GROUP BY 1) n ON n.conversation_id = c.id"
        " WHERE c.status = 'active' AND n.size >= %s"
        " AND (c.coherent_by IS NULL OR n.size >= %s * c.coherent_size)"
        " AND NOT EXISTS (SELECT 1 FROM analysis.audits a WHERE a.conversation_id = c.id AND a.kind = 'coherence'"
        "                 AND n.size < %s * COALESCE(a.size, 0))"
        " AND NOT EXISTS (SELECT 1 FROM analysis.corrections p JOIN analysis.audits a ON a.id = p.audit_id"
        "                 WHERE p.status = 'proposed' AND a.conversation_id = c.id)"
        " ORDER BY n.size DESC", (AUDIT_MIN, GROWTH, GROWTH))).fetchall()]


async def due_fragments(conn: psycopg.AsyncConnection) -> list[tuple[int, int]]:
    """(earlier, later) same-channel `continues` pairs with a short gap, not audited as a pair before."""
    return [tuple(r) for r in await (await conn.execute(
        "SELECT r.a_id, r.b_id FROM analysis.relations r"
        " JOIN analysis.conversations ca ON ca.id = r.a_id JOIN analysis.conversations cb ON cb.id = r.b_id"
        " WHERE r.kind = 'continues' AND ca.container_id = cb.container_id"
        " AND ca.status = 'active' AND cb.status = 'active' AND (r.evidence->>'gap_s')::int < %s"
        " AND NOT EXISTS (SELECT 1 FROM analysis.audits a WHERE a.kind = 'fragment' AND a.conversation_id = r.b_id"
        "                 AND a.other_id = r.a_id) ORDER BY r.id", (int(FRAGMENT_GAP.total_seconds()),))).fetchall()]


async def audit_coherence(conn: psycopg.AsyncConnection, model: JsonModel, model_name: str, run_id: int,
                          conv: int, stats: Counter, lock: asyncio.Lock) -> None:
    ms = await _members(conn, conv)
    if len(ms) < AUDIT_MIN:
        return
    by_id = {m.id: m for m in ms}
    groups = [g for (g,) in await (await conn.execute(
        "SELECT array_agg(sm.message_id ORDER BY sm.message_id) FROM analysis.subtopics s"
        " JOIN analysis.subtopic_members sm ON sm.subtopic_id = s.id WHERE s.conversation_id = %s AND s.level = 0"
        " GROUP BY s.id", (conv,))).fetchall()]
    bounds = boundaries([m.id for m in ms], [[i for i in g if i in by_id] for g in groups])
    answers = await asyncio.gather(*(_ask(model, *around(ms, b[0]), in_context=True) for _, b, _ in bounds))
    separate = [(bd, out) for bd, out in zip(bounds, answers) if out and out["relation"] == "separate"]
    verdict = "over_merged" if separate else "unclear" if None in answers else "coherent"
    first = separate[0][1] if separate else next((o for o in answers if o), None)
    stats[f"audit_{verdict}"] += 1
    stats["audit_boundaries"] += len(bounds)
    async with lock, conn.transaction():   # tasks share the connection: one writer at a time
        (aid,), = await (await conn.execute(
            "INSERT INTO analysis.audits (conversation_id, run_id, model, verdict, split_points, reason, kind, size)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'coherence', %s) RETURNING id",
            (conv, run_id, model_name, verdict, [b[0] for (_, b, _), _ in separate],
             (first or {}).get("reason", "")[:REASON_MAX] or None, len(ms)))).fetchall()
        for (_, _, leaving), _ in separate:
            await conn.execute("INSERT INTO analysis.corrections (op, args, audit_id) VALUES ('split', %s, %s)",
                               (Jsonb({"member": ms[0].id, "leaving": leaving}), aid))
            stats["proposals_split"] += 1
        await conn.execute("UPDATE analysis.conversations SET audited_at = now() WHERE id = %s", (conv,))


async def audit_fragment(conn: psycopg.AsyncConnection, model: JsonModel, model_name: str, run_id: int,
                         a_id: int, b_id: int, stats: Counter, lock: asyncio.Lock) -> None:
    a, b = await _members(conn, a_id), await _members(conn, b_id)
    if not a or not b:
        return
    out = await _ask(model, a[-SEG:], b[:SEG])
    verdict = "unclear" if out is None else "fragmented" if out["same_conversation"] else "separate"
    stats[f"audit_{verdict}"] += 1
    async with lock, conn.transaction():   # tasks share the connection: one writer at a time
        (aid,), = await (await conn.execute(
            "INSERT INTO analysis.audits (conversation_id, other_id, run_id, model, verdict, reason, kind, size)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'fragment', %s) RETURNING id",
            (b_id, a_id, run_id, model_name, verdict, (out or {}).get("reason", "")[:REASON_MAX] or None,
             len(b)))).fetchall()
        if verdict == "fragmented":
            await conn.execute("INSERT INTO analysis.corrections (op, args, audit_id) VALUES ('merge', %s, %s)",
                               (Jsonb({"a": a[0].id, "b": b[0].id}), aid))
            stats["proposals_merge"] += 1


async def audit(conn: psycopg.AsyncConnection, model: JsonModel, model_name: str, run_id: int,
                deadline: float | None = None) -> dict[str, int]:
    stats: Counter = Counter()
    lock = asyncio.Lock()
    jobs = [audit_coherence(conn, model, model_name, run_id, c, stats, lock) for c, _ in await due_coherence(conn)]
    jobs += [audit_fragment(conn, model, model_name, run_id, a, b, stats, lock) for a, b in await due_fragments(conn)]
    for k in range(0, len(jobs), BATCH):
        if deadline is not None and time.monotonic() > deadline:
            stats["audits_deferred"] += len(jobs) - k
            for job in jobs[k:]:
                job.close()
            break
        await asyncio.gather(*jobs[k:k + BATCH])
    return dict(stats)
