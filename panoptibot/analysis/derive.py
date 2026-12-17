"""Derived structure for touched conversations (spec 2, sections 6.4 and 6.5): message vectors in Qdrant with the
nightly backstops, multi-resolution subtopics and grounded titles. Relations are in relations.py.

Graph steps re-embed member messages in memory in the spike's format (instructed, "name: text"), so the spike's
thresholds carry over and no conversation-level vector outlives its messages. Qdrant holds one plain-text document
vector per message (payload: container, conversation, time). Counts and ids only in the output.
"""
from __future__ import annotations

import asyncio
import time
from collections import Counter, defaultdict
from typing import Callable

import numpy as np
import psycopg

from panoptibot.analysis import vectors as V
from panoptibot.analysis.assign import JsonModel, Msg
from panoptibot.analysis.pipeline import MSG_SQL, _msg
from panoptibot.analysis.store import lock_sources

GRAPH_TASK = "Given a chat message, retrieve earlier messages from the same conversation thread"  # the spike's
SUBTOPIC_MIN = 12
RESOLUTIONS = (0.02, 0.08, 0.2)
KNN, KNN_MIN, KNN_WEIGHT = 3, 0.5, 0.5
TITLE_MIN_SIZE = 3
TITLE_SHOWN = 120
TITLE_TEXT_MAX = 400
TITLE_ATTEMPTS = 3
TITLE_BATCH = 16
EMBED_BATCH = 512

Encode = Callable[[list[str]], np.ndarray]  # texts -> normalised vectors


def graph_text(m: Msg) -> str:
    text = m.text if m.text.strip() else ("[attachment]" if m.has_media else "[empty]")
    return f"Instruct: {GRAPH_TASK}\nQuery:" + f"{m.author_name}: {text}"[:1000]


# ---------------- pure algorithms (the spike's graph.py, under tests) ----------------
def subtopic_levels(ids: list[int], replies: dict[int, int], vecs: np.ndarray) -> list[list[list[int]]]:
    """Per resolution, the groups (sorted message ids, at least 3) of multi-resolution Leiden (CPM, seed 0) over
    explicit reply edges (weight 1) and within-conversation semantic kNN edges (top 3 above 0.5, weight sim/2)."""
    import igraph as ig
    import leidenalg

    pos = {m: k for k, m in enumerate(ids)}
    edges, weights = [], []
    for c, p in replies.items():
        if c in pos and p in pos and c != p:
            edges.append((pos[c], pos[p]))
            weights.append(1.0)
    sims = vecs @ vecs.T
    np.fill_diagonal(sims, -1)
    for a in range(len(ids)):
        for b in np.argsort(-sims[a])[:KNN]:
            if sims[a, b] > KNN_MIN:
                edges.append((a, int(b)))
                weights.append(float(sims[a, b]) * KNN_WEIGHT)
    g = ig.Graph(n=len(ids), edges=edges)
    g.es["weight"] = weights
    levels = []
    for res in RESOLUTIONS:
        part = leidenalg.find_partition(g, leidenalg.CPMVertexPartition, weights="weight",
                                        resolution_parameter=res, seed=0)
        levels.append(sorted((sorted(ids[v] for v in comm) for comm in part if len(comm) >= 3), key=lambda x: x[0]))
    return levels


# ---------------- database steps ----------------
async def touched_conversations(conn: psycopg.AsyncConnection) -> list[int]:
    """Active conversations marked stale: new, changed membership, an edit or deletion among their messages, or a
    derive step that did not finish. Titles clear the mark, so unfinished work carries over to the next run."""
    return [c for (c,) in await (await conn.execute(
        "SELECT id FROM analysis.conversations WHERE status = 'active' AND text_stale ORDER BY id")).fetchall()]


async def members(conn: psycopg.AsyncConnection, conv_ids: list[int]) -> dict[int, list[Msg]]:
    out: dict[int, list[Msg]] = defaultdict(list)
    for row in await (await conn.execute(
            "SELECT a.conversation_id, r.* FROM analysis.assignments a JOIN LATERAL (" + MSG_SQL +
            " WHERE m.id = a.message_id) r ON true WHERE a.conversation_id = ANY(%s) ORDER BY r.id",
            (conv_ids,))).fetchall():
        out[row[0]].append(_msg(row[1:]))
    return out


async def sync_vectors(conn: psycopg.AsyncConnection, encode_doc: Encode, dim: int, qurl: str, qkey: str,
                       run_id: int) -> dict[str, int]:
    """Embed assigned messages without a point, re-check written ids against v_messages, and refresh the
    conversation payload of points this run reassigned."""
    V.ensure_collection(qurl, qkey, dim)
    have = V.point_ids(qurl, qkey)
    rows = await (await conn.execute(
        "SELECT a.message_id, a.conversation_id, a.run_id = %s FROM analysis.assignments a"
        " JOIN v_messages m ON m.id = a.message_id", (run_id,))).fetchall()
    assigned = {mid: (cid, moved) for mid, cid, moved in rows}
    missing = sorted(set(assigned) - have)
    written = 0
    for k in range(0, len(missing), EMBED_BATCH):
        batch = missing[k:k + EMBED_BATCH]
        msgs = [_msg(r) for r in await (await conn.execute(MSG_SQL + " WHERE m.id = ANY(%s) ORDER BY m.id",
                                                           (batch,))).fetchall()]
        if not msgs:
            continue
        vecs = encode_doc([m.text if m.text.strip() else ("[attachment]" if m.has_media else "[empty]") for m in msgs])
        V.upsert_points(qurl, qkey, [
            {"id": m.id, "vector": v.tolist(),
             "payload": {"container": m.container_id, "conversation": assigned[m.id][0], "t": int(m.at.timestamp())}}
            for m, v in zip(msgs, vecs)])
        written += len(msgs)
        gone = sorted({m.id for m in msgs} - {r[0] for r in await (await conn.execute(
            "SELECT id FROM v_messages WHERE id = ANY(%s)", ([m.id for m in msgs],))).fetchall()})
        if gone:  # left while we embedded: the purge queue may already have run
            V.delete_points(qurl, qkey, gone)
    by_conv: dict[int, list[int]] = defaultdict(list)
    for mid, (cid, moved) in assigned.items():
        if moved and mid in have:
            by_conv[cid].append(mid)
    for cid, ids in by_conv.items():
        V.set_conversation(qurl, qkey, cid, ids)
    return {"vectors_written": written, "vector_payloads_updated": sum(map(len, by_conv.values()))}


async def sweep_vectors(conn: psycopg.AsyncConnection, qurl: str, qkey: str) -> dict[str, int]:
    """The nightly backstop: delete every point whose message is no longer in v_messages. No GPU needed."""
    have = V.point_ids(qurl, qkey)
    visible = {r[0] for r in await (await conn.execute(
        "SELECT id FROM v_messages WHERE id = ANY(%s)", (sorted(have),))).fetchall()} if have else set()
    stray = sorted(have - visible)
    for k in range(0, len(stray), V.PURGE_BATCH):
        V.delete_points(qurl, qkey, stray[k:k + V.PURGE_BATCH])
    return {"vectors_swept": len(stray)}


async def write_subtopics(conn: psycopg.AsyncConnection, encode_graph: Encode, run_id: int,
                          conv_ids: list[int]) -> dict[str, int]:
    stats: Counter = Counter()
    by_conv = await members(conn, conv_ids)
    for cid in conv_ids:
        ms = by_conv.get(cid, [])
        async with conn.transaction():
            await conn.execute("DELETE FROM analysis.subtopics WHERE conversation_id = %s", (cid,))
            if len(ms) < SUBTOPIC_MIN:
                continue
            ids = [m.id for m in ms]
            levels = subtopic_levels(ids, {m.id: m.reply_to_id for m in ms if m.reply_to_id}, encode_graph(
                [graph_text(m) for m in ms]))
            visible = set(await lock_sources(conn, ids))
            previous: list[tuple[int, set[int]]] = []
            for level, groups in enumerate(levels):
                current = []
                for g in groups:
                    g = [m for m in g if m in visible]
                    if len(g) < 3:
                        continue
                    parent = max(previous, key=lambda p: len(p[1] & set(g)), default=None)
                    sid = (await (await conn.execute(
                        "INSERT INTO analysis.subtopics (conversation_id, level, parent_id, text_stale, run_id)"
                        " VALUES (%s, %s, %s, true, %s) RETURNING id",
                        (cid, level, parent[0] if parent else None, run_id))).fetchone())[0]
                    await conn.execute("INSERT INTO analysis.subtopic_members (subtopic_id, message_id)"
                                       " SELECT %s, unnest(%s::bigint[])", (sid, g))
                    current.append((sid, set(g)))
                    stats[f"subtopics_level{level}"] += 1
                previous = current
            stats["conversations_with_subtopics"] += 1
    return dict(stats)


# ---------------- titles (titles.py, without the private topic probes) ----------------
STYLE = ("Write plainly and specifically, like a careful archivist. No slogans, no hype, no em dashes. Never use the "
         "patterns 'it's not X, it's Y' or 'X was this. You didn't.'. Describe only what the messages show.")
TITLE_SCHEMA = {"type": "object", "required": ["title", "description", "evidence", "subtopics"], "properties": {
    "title": {"type": "string"}, "description": {"type": "string"},
    "evidence": {"type": "array", "items": {"type": "integer"}},
    "subtopics": {"type": "array", "items": {"type": "object", "required": ["group", "title"],
                                              "properties": {"group": {"type": "integer"}, "title": {"type": "string"}}}}}}


def title_prompt(ms: list[Msg], groups: list[list[int]]) -> tuple[str, dict[int, int]]:
    """Returns the prompt and its local number -> message id map (the messages shown)."""
    shown = ms if len(ms) <= TITLE_SHOWN else ms[:TITLE_SHOWN // 2] + ms[-TITLE_SHOWN // 2:]
    local = {k: m.id for k, m in enumerate(shown, start=1)}
    num = {mid: k for k, mid in local.items()}
    body = "\n".join(f"[{num[m.id]}] {m.author_name}: {(m.text or '[attachment]')[:TITLE_TEXT_MAX]}" for m in shown)
    gtxt = "\n".join(f"group {k}: {len(g)} messages, shown ones {[num[i] for i in g if i in num][:12]}"
                     for k, g in enumerate(groups))
    prompt = (f"Below is one conversation recovered from a group chat. Message numbers are in brackets.\n\n{body}\n\n"
              f"Return JSON with:\n- title: 3 to 8 words naming what the conversation is about\n"
              f"- description: one or two sentences; every claim must be supported by a message you cite\n"
              f"- evidence: the numbers of the 1 to 4 messages that best support the description\n"
              f"- subtopics: for each group below, a short title; empty list if there are no groups\n{gtxt}\n\n"
              f"{STYLE} Use English for the title and description; keep names and terms as written.")
    return prompt, local


async def write_titles(conn: psycopg.AsyncConnection, model: JsonModel, run_id: int, conv_ids: list[int],
                       deadline: float | None = None) -> dict[str, int]:
    stats: Counter = Counter()
    by_conv = await members(conn, conv_ids)
    lock = asyncio.Lock()

    async def one(cid: int) -> None:
            if deadline is not None and time.monotonic() > deadline:
                stats["titles_deferred"] += 1
                return
            ms = by_conv.get(cid, [])
            if len(ms) < TITLE_MIN_SIZE:  # too small to describe: clear any old text so it is not retried nightly
                async with lock:
                    await conn.execute("UPDATE analysis.conversations SET title = NULL, description = NULL,"
                                       " text_source_ids = '{}', text_stale = false WHERE id = %s", (cid,))
                return
            subs = await (await conn.execute(
                "SELECT s.id, array_agg(sm.message_id ORDER BY sm.message_id) FROM analysis.subtopics s"
                " JOIN analysis.subtopic_members sm ON sm.subtopic_id = s.id WHERE s.conversation_id = %s AND s.level = 1"
                " GROUP BY s.id ORDER BY min(sm.message_id)", (cid,))).fetchall()
            prompt, local = title_prompt(ms, [g for _, g in subs])
            out = None
            for attempt in range(TITLE_ATTEMPTS):
                out = await model.json(prompt, TITLE_SCHEMA, think=False, max_tokens=2000, temperature=0.3 * attempt)
                if out is not None and isinstance(out.get("title"), str) and isinstance(out.get("evidence"), list):
                    break
                out = None
            if out is None:
                stats["titles_failed"] += 1
                return
            evidence = [local[k] for k in out["evidence"] if isinstance(k, int) and k in local]
            description = out.get("description") if evidence else None  # ungrounded descriptions are dropped
            stats["titles_written"] += 1
            stats["descriptions_ungrounded"] += description is None
            async with lock, conn.transaction():   # tasks share the connection: one writer at a time
                await lock_sources(conn, list(local.values()))
                await conn.execute(
                    "UPDATE analysis.conversations SET title = %s, description = %s, text_source_ids = %s,"
                    " text_stale = false, run_id = %s, updated_at = now() WHERE id = %s",
                    (str(out["title"])[:200], description and str(description)[:600], sorted(local.values()), run_id, cid))
                for item in out.get("subtopics") or []:
                    k = item.get("group") if isinstance(item, dict) else None
                    if isinstance(k, int) and 0 <= k < len(subs) and isinstance(item.get("title"), str):
                        sources = sorted(set(subs[k][1]) & set(local.values()))
                        if sources:
                            await conn.execute("UPDATE analysis.subtopics SET title = %s, text_source_ids = %s,"
                                               " text_stale = false WHERE id = %s", (item["title"][:200], sources, subs[k][0]))
                            stats["subtopic_titles"] += 1

    for k in range(0, len(conv_ids), TITLE_BATCH):
        await asyncio.gather(*map(one, conv_ids[k:k + TITLE_BATCH]))
    return dict(stats)
