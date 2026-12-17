"""Relations between conversations (spec 2, section 6.4, revised 2026-12-17).

Shared participants, closeness in time, similar content and explicit cross-conversation replies only nominate
candidates. Each candidate is judged by the assignment model, which must cite messages on both sides before a
typed relation is kept:
- `continues`: the later conversation resumes the earlier discussion;
- `references`: it points back to something specific in the earlier one but is about something else;
- `recurring_topic`: the same specific subject, discussed independently;
- `similar`: content similarity without an established relationship (the judge found none, or cited nothing).
Candidates the judge rejects that were not similar are dropped, so a conversation may have no relations at all.
Explicit cross-conversation replies stay observations (`analysis.reply_links`) and are never copied here.

Candidates are written by the GPU step (they need message vectors for the excerpts); judging runs later with the
LLM and is resumable, because unjudged rows keep kind `candidate`. Ids and codes only in the rows and the output.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from panoptibot.analysis.assign import JsonModel, Msg
from panoptibot.analysis.derive import graph_text, members
from panoptibot.analysis.pipeline import MSG_SQL, _msg

RELATION_MIN_SIZE = 3
RELATION_WINDOW = timedelta(days=30)
SIMILAR_COS = 0.35            # the spike's floor; the effective cut is the window's 95th percentile
PARTICIPANT_COS = 0.15        # shared people and closeness in time need at least this much topical overlap
PARTICIPANT_GAP = timedelta(days=7)
CANDIDATES_PER_CONVERSATION = 3
SHOWN_EDGE, SHOWN_SIMILAR = 8, 6
JUDGE_TEXT_MAX = 300
JUDGE_BATCH = 16
KINDS = ("continues", "references", "recurring_topic")

Encode = Callable[[list[str]], np.ndarray]

PROMPT = """Below are excerpts from two conversations recovered from the same Discord server. Conversation A started first. {where} {gap} {shared}

Conversation A{atitle}:
{a}

Conversation B{btitle}:
{b}

How does B relate to A?
- "continues": B resumes A's discussion after a pause. It takes up the same question, problem, plan or story, and B's messages build on what was said in A.
- "references": B points back to something specific from A (a result, a decision, a link, a quote, "as we discussed"), but B is mainly about something else.
- "recurring_topic": A and B discuss the same specific subject independently. B does not depend on A.
- "none": they share only people, words or a broad theme, or the excerpts do not show a connection.
Shared participants and closeness in time are not evidence by themselves. Choose "none" when unsure.
Cite the message numbers that show the connection: at least one from A and one from B, unless the answer is "none".
Return JSON with "relation", "evidence_a" and "evidence_b" (lists of numbers) and "confidence" ("low", "medium" or "high")."""
SCHEMA = {"type": "object", "required": ["relation", "evidence_a", "evidence_b", "confidence"], "properties": {
    "relation": {"type": "string", "enum": [*KINDS, "none"]},
    "evidence_a": {"type": "array", "items": {"type": "integer"}},
    "evidence_b": {"type": "array", "items": {"type": "integer"}},
    "confidence": {"type": "string", "enum": ["low", "medium", "high"]}}}
PROMPT_SHA = hashlib.sha256((PROMPT + json.dumps(SCHEMA)).encode()).hexdigest()[:16]


def config() -> dict[str, Any]:
    return {"relations": {"prompt_sha": PROMPT_SHA, "thinking": True, "similar_cos": SIMILAR_COS,
                          "participant_cos": PARTICIPANT_COS, "participant_gap_days": PARTICIPANT_GAP.days,
                          "candidates_per_conversation": CANDIDATES_PER_CONVERSATION,
                          "window_days": RELATION_WINDOW.days, "shown": [SHOWN_EDGE, SHOWN_SIMILAR]}}


@dataclass
class ConvInfo:
    id: int
    container: int
    start: datetime
    end: datetime
    authors: frozenset[int]
    centroid: np.ndarray


@dataclass
class Candidate:
    a: int                      # the earlier-starting conversation
    b: int
    sim: float
    shared: int
    gap_s: int                  # b's first message minus a's last, negative when they overlap
    via: tuple[str, ...]        # reply, similarity, participants


def candidates(convs: list[ConvInfo], mu: np.ndarray, touched: set[int],
               replied: set[frozenset[int]] = frozenset()) -> list[Candidate]:
    """Pairs touching `touched` that deserve a judgement: an explicit reply between them, similarity above the
    spike's cut, or shared participants within PARTICIPANT_GAP with some topical overlap. At most
    CANDIDATES_PER_CONVERSATION per conversation, strongest first; reply pairs are always kept."""
    if len(convs) < 2:
        return []
    v = np.stack([c.centroid - mu for c in convs])
    v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
    s = v @ v.T
    cut = SIMILAR_COS if len(convs) < 3 else max(SIMILAR_COS, float(np.percentile(s[np.triu_indices(len(convs), 1)], 95)))
    found = []
    for x in range(len(convs)):
        for y in range(x + 1, len(convs)):
            a, b = sorted((convs[x], convs[y]), key=lambda c: (c.start, c.id))
            if a.id not in touched and b.id not in touched:
                continue
            sim, shared = float(s[x, y]), len(a.authors & b.authors)
            gap = b.start - a.end
            via = tuple(name for name, hit in (
                ("reply", frozenset((a.id, b.id)) in replied),
                ("similarity", sim >= cut),
                ("participants", shared > 0 and gap <= PARTICIPANT_GAP and sim >= PARTICIPANT_COS)) if hit)
            if via:
                found.append(Candidate(a.id, b.id, round(sim, 3), shared, int(gap.total_seconds()), via))
    found.sort(key=lambda c: ("reply" not in c.via, -c.sim))
    per: Counter = Counter()
    out = []
    for c in found:
        if "reply" in c.via:                    # observed links never use up the cap
            out.append(c)
        elif per[c.a] < CANDIDATES_PER_CONVERSATION and per[c.b] < CANDIDATES_PER_CONVERSATION:
            out.append(c)
            per[c.a] += 1
            per[c.b] += 1
    return out


def excerpt_ids(a: list[Msg], b: list[Msg], va: np.ndarray, vb: np.ndarray,
                replies: dict[int, int]) -> tuple[list[int], list[int]]:
    """What the judge sees: A's last and B's first SHOWN_EDGE messages, each side's SHOWN_SIMILAR messages closest to
    the other side's centroid, and both ends of explicit replies between them. Chronological."""
    def closest(ms: list[Msg], vs: np.ndarray, other: np.ndarray) -> list[int]:
        order = np.argsort(-(vs @ other.mean(0)))[:SHOWN_SIMILAR]
        return [ms[k].id for k in order]
    ids_a, ids_b = {m.id for m in a}, {m.id for m in b}
    shown_a = {m.id for m in a[-SHOWN_EDGE:]} | set(closest(a, va, vb))
    shown_b = {m.id for m in b[:SHOWN_EDGE]} | set(closest(b, vb, va))
    for child, parent in replies.items():
        if child in ids_b and parent in ids_a:
            shown_a.add(parent), shown_b.add(child)
        elif child in ids_a and parent in ids_b:
            shown_a.add(child), shown_b.add(parent)
    return sorted(shown_a), sorted(shown_b)


async def suppressed(conn: psycopg.AsyncConnection) -> set[frozenset[int]]:
    """Conversation pairs a run must not relate: accepted `unrelate` corrections (resolved through current
    membership) and pairs that already carry a correction's relation."""
    rows = await (await conn.execute(
        "SELECT ca.conversation_id, cb.conversation_id FROM analysis.corrections c"
        " JOIN analysis.assignments ca ON ca.message_id = (c.args->>'a')::bigint"
        " JOIN analysis.assignments cb ON cb.message_id = (c.args->>'b')::bigint"
        " WHERE c.op = 'unrelate' AND c.status = 'accepted'"
        " UNION SELECT a_id, b_id FROM analysis.relations WHERE origin = 'correction'")).fetchall()
    return {frozenset(r) for r in rows}


async def write_candidates(conn: psycopg.AsyncConnection, encode_graph: Encode, run_id: int,
                           conv_ids: list[int]) -> dict[str, int]:
    """Replace the run relations of touched conversations with fresh candidates, against active conversations
    within RELATION_WINDOW of them in any container."""
    touched = set(conv_ids)
    spans = await (await conn.execute(
        "SELECT a.conversation_id, min(m.created_at), max(m.created_at) FROM analysis.assignments a"
        " JOIN v_messages m ON m.id = a.message_id JOIN analysis.conversations c ON c.id = a.conversation_id"
        " WHERE c.status = 'active' GROUP BY 1 HAVING count(*) >= %s", (RELATION_MIN_SIZE,))).fetchall()
    span = {c: (s, e) for c, s, e in spans}
    skip = await suppressed(conn)
    stats: Counter = Counter()
    # 30-day bins of touched conversations keep each window bounded during a long backfill
    bins: list[list[tuple]] = []
    for s, e in sorted((span[c] for c in touched if c in span), key=lambda x: x[1]):
        if bins and e - bins[-1][0][1] <= RELATION_WINDOW:
            bins[-1].append((s, e))
        else:
            bins.append([(s, e)])
    for group in bins:
        lo, hi = min(x[0] for x in group) - RELATION_WINDOW, max(x[1] for x in group) + RELATION_WINDOW
        window = [c for c, (s, e) in span.items() if e >= lo and s <= hi]
        by_conv = await members(conn, window)
        msgs = [m for c in window for m in by_conv.get(c, [])]
        if not msgs:
            continue
        vecs = encode_graph([graph_text(m) for m in msgs])
        infos, vec_of, k = [], {}, 0
        for c in window:
            ms = by_conv.get(c, [])
            vec_of[c] = vecs[k:k + len(ms)]
            if len(ms) >= RELATION_MIN_SIZE:
                infos.append(ConvInfo(c, ms[0].container_id, ms[0].at, ms[-1].at,
                                      frozenset(m.author_id for m in ms), vec_of[c].mean(0)))
            k += len(ms)
        links = await (await conn.execute(
            "SELECT message_id, parent_id, conversation_id, parent_conversation_id FROM analysis.reply_links"
            " WHERE conversation_id <> parent_conversation_id AND conversation_id = ANY(%s)", (window,))).fetchall()
        replies = {child: parent for child, parent, _, _ in links}
        replied = {frozenset((c, p)) for _, _, c, p in links}
        mine = sorted(touched & set(window))
        found = [c for c in candidates(infos, vecs.mean(0), touched & set(window), replied)
                 if frozenset((c.a, c.b)) not in skip]
        async with conn.transaction():
            await conn.execute("DELETE FROM analysis.relations WHERE origin = 'run' AND (a_id = ANY(%s) OR b_id = ANY(%s))",
                               (mine, mine))
            for c in found:
                shown_a, shown_b = excerpt_ids(by_conv[c.a], by_conv[c.b], vec_of[c.a], vec_of[c.b], replies)
                evidence = {"via": list(c.via), "shared_participants": c.shared, "gap_s": c.gap_s,
                            "shown_a": shown_a, "shown_b": shown_b}
                await conn.execute("INSERT INTO analysis.relations (a_id, b_id, kind, score, evidence, origin, run_id)"
                                   " VALUES (%s, %s, 'candidate', %s, %s, 'run', %s)",
                                   (c.a, c.b, c.sim, Jsonb(evidence), run_id))
                stats["relation_candidates"] += 1
                for v in c.via:
                    stats[f"relation_candidates_via_{v}"] += 1
    return dict(stats)


def _gap_words(seconds: int) -> str:
    if seconds <= 0:
        return "They overlap in time."
    hours = seconds / 3600
    span = f"{hours:.0f} hours" if hours < 48 else f"{hours / 24:.0f} days"
    return f"B started {span} after A's last message."


def judge_prompt(a: list[Msg], b: list[Msg], ev: dict, titles: tuple[str | None, str | None]) -> str:
    def lines(ms: list[Msg], side: str) -> str:
        return "\n".join(f"[{side}{k}] {m.at:%Y-%m-%d %H:%M} {m.author_name}: "
                         f"{(m.text or ('[attachment]' if m.has_media else '[empty]'))[:JUDGE_TEXT_MAX]}"
                         for k, m in enumerate(ms, start=1))
    same = a[0].container_id == b[0].container_id
    shared = ev.get("shared_participants", 0)
    return PROMPT.format(
        where="Both are in the same channel." if same else "They are in different channels.",
        gap=_gap_words(int(ev.get("gap_s", 0))),
        shared=f"{shared} {'person' if shared == 1 else 'people'} took part in both.",
        atitle=f" (titled \"{titles[0]}\")" if titles[0] else "", btitle=f" (titled \"{titles[1]}\")" if titles[1] else "",
        a=lines(a, "A"), b=lines(b, "B"))


def verdict(out: dict | None, a: list[Msg], b: list[Msg], via: list[str]) -> tuple[str | None, dict]:
    """The stored kind (None: drop the candidate) and the judgement evidence, as ids and codes."""
    if not isinstance(out, dict) or out.get("relation") not in (*KINDS, "none"):
        return ("similar" if "similarity" in via else None), {"judged": "invalid"}
    ea = sorted({a[k - 1].id for k in out.get("evidence_a") or [] if isinstance(k, int) and 1 <= k <= len(a)})
    eb = sorted({b[k - 1].id for k in out.get("evidence_b") or [] if isinstance(k, int) and 1 <= k <= len(b)})
    judged = {"judged": out["relation"], "confidence": out.get("confidence"), "evidence_a": ea, "evidence_b": eb}
    if out["relation"] in KINDS and ea and eb:
        return out["relation"], judged
    if out["relation"] in KINDS:
        judged["ungrounded"] = True
    return ("similar" if "similarity" in via else None), judged


async def judge_relations(conn: psycopg.AsyncConnection, model: JsonModel, run_id: int,
                          deadline: float | None = None) -> dict[str, int]:
    stats: Counter = Counter()
    pending = await (await conn.execute(
        "SELECT r.id, r.evidence, ca.title, cb.title FROM analysis.relations r"
        " JOIN analysis.conversations ca ON ca.id = r.a_id JOIN analysis.conversations cb ON cb.id = r.b_id"
        " WHERE r.kind = 'candidate' ORDER BY r.id")).fetchall()

    async def one(rid: int, ev: dict, ta: str | None, tb: str | None) -> None:
        ids = ev.get("shown_a", []) + ev.get("shown_b", [])
        got = {m.id: m for m in map(_msg, await (await conn.execute(
            MSG_SQL + " WHERE m.id = ANY(%s) ORDER BY m.id", (ids,))).fetchall())}
        a = [got[i] for i in ev.get("shown_a", []) if i in got]
        b = [got[i] for i in ev.get("shown_b", []) if i in got]
        if not a or not b:                       # its messages were deleted or withheld since
            await conn.execute("DELETE FROM analysis.relations WHERE id = %s AND kind = 'candidate'", (rid,))
            stats["relations_dropped_gone"] += 1
            return
        out = await model.json(judge_prompt(a, b, ev, (ta, tb)), SCHEMA, think=True, max_tokens=4096)
        kind, judged = verdict(out, a, b, ev.get("via", []))
        stats["relations_judged"] += 1
        stats["relations_ungrounded"] += bool(judged.get("ungrounded"))
        if kind is None:
            await conn.execute("DELETE FROM analysis.relations WHERE id = %s AND kind = 'candidate'", (rid,))
            stats["relations_dropped"] += 1
        else:
            await conn.execute("UPDATE analysis.relations SET kind = %s, evidence = evidence || %s, run_id = %s"
                               " WHERE id = %s AND kind = 'candidate'", (kind, Jsonb(judged), run_id, rid))
            stats[f"relations_{kind}"] += 1

    for k in range(0, len(pending), JUDGE_BATCH):
        if deadline is not None and time.monotonic() > deadline:
            stats["relations_deferred"] += len(pending) - k
            break
        await asyncio.gather(*(one(*row) for row in pending[k:k + JUDGE_BATCH]))
    return dict(stats)
