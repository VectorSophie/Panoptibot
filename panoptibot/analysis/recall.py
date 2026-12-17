"""Admin /recall (spec 2, section 8), bot side: embed the query on the GPU host's endpoint, search Qdrant, group the
hits by conversation (or subtopic) through the current assignments, and build cards whose quotes are read live from
v_messages, so nothing deleted or withheld since indexing appears. Ordered by similarity only; no lexical fallback.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime

import aiohttp
import psycopg

from panoptibot.analysis import vectors as V

SEARCH_LIMIT = 100
RESULTS = 4
QUOTES = 3
QUOTE_MAX = 220
RELATED = 4
TYPED = ("continues", "references", "recurring_topic")


class Unavailable(RuntimeError):
    """Says which dependency is down; shown to the admin."""


async def embed_query(url: str, token: str, query: str) -> list[float]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as s:
            async with s.post(f"{url.rstrip('/')}/embed", json={"query": query},
                              headers={"Authorization": f"Bearer {token}"}) as r:
                if r.status != 200:
                    raise Unavailable(f"the embedding service answered {r.status}")
                return (await r.json())["vector"]
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise Unavailable("the embedding service on the GPU host is unreachable") from exc


def search(qurl: str, qkey: str, vector: list[float], containers: list[int] | None, since: datetime | None,
           until: datetime | None) -> list[tuple[int, float]]:
    must: list[dict] = []
    if containers is not None:
        must.append({"key": "container", "match": {"any": containers}})
    if since or until:
        must.append({"key": "t", "range": {k: int(v.timestamp()) for k, v in (("gte", since), ("lt", until)) if v}})
    body = {"vector": vector, "limit": SEARCH_LIMIT, "with_payload": False}
    if must:
        body["filter"] = {"must": must}
    try:
        return [(int(p["id"]), float(p["score"])) for p in V.qdrant(qurl, qkey, "POST", "/points/search", body)["result"]]
    except OSError as exc:
        raise Unavailable("Qdrant is unreachable") from exc


async def containers_of(conn: psycopg.AsyncConnection, channel: int) -> list[int]:
    """A channel and the threads started from its messages."""
    rows = await (await conn.execute("SELECT container_id FROM analysis.thread_starts WHERE starter_container_id = %s",
                                     (channel,))).fetchall()
    return [channel] + [r[0] for r in rows]


@dataclass
class Line:
    id: int
    channel: int
    author: str
    at: datetime
    text: str
    hit: bool = False


@dataclass
class Card:
    conversation: int
    subtopic_title: str | None
    title: str | None
    channel: int
    channel_name: str
    start: datetime
    end: datetime
    size: int
    participants: int
    score: float
    first: int
    quotes: list[list[Line]] = field(default_factory=list)
    related: list[tuple[str, str | None, int, int]] = field(default_factory=list)  # (how, title, channel, first msg)


async def group(conn: psycopg.AsyncConnection, hits: list[tuple[int, float]], granularity: str) -> list[dict]:
    """Groups of visible, assigned hits: best similarity first, ties to more matching members."""
    score = dict(hits)
    rows = await (await conn.execute(
        "SELECT a.message_id, a.conversation_id,"
        " (SELECT s.id FROM analysis.subtopic_members sm JOIN analysis.subtopics s ON s.id = sm.subtopic_id"
        "   WHERE sm.message_id = a.message_id AND s.level = 1 LIMIT 1)"
        " FROM analysis.assignments a JOIN analysis.conversations c ON c.id = a.conversation_id"
        " WHERE a.message_id = ANY(%s) AND c.status = 'active'"
        " AND EXISTS (SELECT 1 FROM v_messages m WHERE m.id = a.message_id)", (list(score),))).fetchall()
    groups: dict[tuple, dict] = {}
    for mid, conv, sub in rows:
        key = (conv, sub if granularity == "subtopic" else None)
        g = groups.setdefault(key, {"conversation": conv, "subtopic": key[1], "hits": []})
        g["hits"].append(mid)
    for g in groups.values():
        g["hits"].sort(key=lambda m: -score[m])
        g["score"] = score[g["hits"][0]]
    return sorted(groups.values(), key=lambda g: (-g["score"], -len(g["hits"])))


async def _lines(conn: psycopg.AsyncConnection, ids: list[int]) -> dict[int, Line]:
    rows = await (await conn.execute(
        "SELECT m.id, m.channel_id, COALESCE(u.display_name, 'someone'), m.created_at, m.content"
        " FROM v_messages m LEFT JOIN v_members u ON u.id = m.author_id WHERE m.id = ANY(%s)", (ids,))).fetchall()
    return {r[0]: Line(r[0], r[1], r[2], r[3], (r[4] or "[attachment]")[:QUOTE_MAX]) for r in rows}


async def card(conn: psycopg.AsyncConnection, g: dict) -> Card | None:
    conv = g["conversation"]
    members = [r[0] for r in await (await conn.execute(
        "SELECT a.message_id FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
        " WHERE a.conversation_id = %s ORDER BY a.message_id", (conv,))).fetchall()]
    if not members:
        return None
    info = await (await conn.execute(
        "SELECT CASE WHEN c.text_stale THEN NULL ELSE c.title END, min(m.channel_id), min(m.created_at),"
        " max(m.created_at), count(*), count(DISTINCT m.author_id),"
        " (SELECT name FROM channels WHERE id = min(m.channel_id))"
        " FROM analysis.conversations c JOIN analysis.assignments a ON a.conversation_id = c.id"
        " JOIN v_messages m ON m.id = a.message_id WHERE c.id = %s GROUP BY c.id", (conv,))).fetchone()
    sub_title = None
    if g["subtopic"]:
        (sub_title,) = await (await conn.execute(
            "SELECT CASE WHEN text_stale THEN NULL ELSE title END FROM analysis.subtopics WHERE id = %s",
            (g["subtopic"],))).fetchone()
    position = {m: k for k, m in enumerate(members)}
    cited = [m for m in g["hits"] if m in position][:QUOTES]
    around = sorted({members[j] for m in cited for j in (position[m] - 1, position[m], position[m] + 1)
                     if 0 <= j < len(members)})
    text = await _lines(conn, around + [members[0]])
    out = Card(conv, sub_title, info[0], info[1], info[6] or "unknown", info[2], info[3], info[4], info[5],
               g["score"], members[0])
    for m in sorted(cited, key=position.get):
        out.quotes.append([replace(text[members[j]], hit=members[j] == m) for j in (position[m] - 1, position[m],
                           position[m] + 1) if 0 <= j < len(members) and members[j] in text])
    related = await (await conn.execute(
        "SELECT DISTINCT 'replies', parent_conversation_id FROM analysis.reply_links"
        "  WHERE conversation_id = %s AND parent_conversation_id <> %s"
        " UNION SELECT DISTINCT 'replies', conversation_id FROM analysis.reply_links"
        "  WHERE parent_conversation_id = %s AND conversation_id <> %s"
        " UNION SELECT kind, CASE WHEN a_id = %s THEN b_id ELSE a_id END FROM analysis.relations"
        "  WHERE %s IN (a_id, b_id) AND kind = ANY(%s)",
        (conv, conv, conv, conv, conv, conv, list(TYPED)))).fetchall()
    for how, other in related[:RELATED]:
        row = await (await conn.execute(
            "SELECT CASE WHEN c.text_stale THEN NULL ELSE c.title END, m.channel_id, m.id"
            " FROM analysis.conversations c JOIN analysis.assignments a ON a.conversation_id = c.id"
            " JOIN v_messages m ON m.id = a.message_id WHERE c.id = %s AND c.status = 'active'"
            " ORDER BY m.id LIMIT 1", (other,))).fetchone()
        if row:
            out.related.append((how.replace("_", " "), row[0], row[1], row[2]))
    return out


async def recall(conn: psycopg.AsyncConnection, vector: list[float], qurl: str, qkey: str, granularity: str,
                 channel: int | None, since: datetime | None, until: datetime | None) -> list[Card]:
    containers = await containers_of(conn, channel) if channel else None
    hits = await asyncio.to_thread(search, qurl, qkey, vector, containers, since, until)
    cards = []
    for g in await group(conn, hits, granularity):
        c = await card(conn, g)
        if c:
            cards.append(c)
        if len(cards) == RESULTS:
            break
    return cards


async def coverage(conn: psycopg.AsyncConnection) -> tuple[int, int]:
    """(containers being analysed, containers with messages)."""
    return tuple(await (await conn.execute(
        "SELECT (SELECT count(*) FROM analysis.containers), (SELECT count(DISTINCT channel_id) FROM v_messages)"
    )).fetchone())


def jump(guild: int, channel: int, message: int) -> str:
    return f"https://discord.com/channels/{guild}/{channel}/{message}"
