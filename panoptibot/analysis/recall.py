"""Admin /recall (spec 2, section 8), bot side: embed the query on the GPU host's endpoint, search Qdrant, group the
hits by conversation (or subtopic) through the current assignments, and build cards whose quotes are read live from
v_messages, so nothing deleted or withheld since indexing appears. Ordered by similarity only; no lexical fallback.

Names and dates in the query narrow the results (hints): member names and phrases like "early December" or "a
couple of weeks ago" keep only conversations with those people in that window, unless that leaves nothing. In the
known-item evaluation (experiments/recall_eval) this deterministic parser lifted who-and-when queries from 0.37 to
0.54 recall@4, matching a local-LLM parser, at no cost to other queries.
"""
from __future__ import annotations

import asyncio
import re
import time
import urllib.error
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import aiohttp
import psycopg

from panoptibot.analysis import vectors as V

SEARCH_LIMIT = 100
SEARCH_TRIES = 3              # Qdrant once refused one query during the reranking benchmark; a retry got through
SEARCH_TIMEOUT = 10           # seconds per try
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
           until: datetime | None, stats: dict | None = None) -> list[tuple[int, float]]:
    """Message hits, best first. Retries a refused connection, a timeout or a 5xx up to SEARCH_TRIES times; a 4xx
    is a malformed request and fails at once. `stats`, when given, gets the number of tries."""
    must: list[dict] = []
    if containers is not None:
        must.append({"key": "container", "match": {"any": containers}})
    if since or until:
        must.append({"key": "t", "range": {k: int(v.timestamp()) for k, v in (("gte", since), ("lt", until)) if v}})
    body = {"vector": vector, "limit": SEARCH_LIMIT, "with_payload": False}
    if must:
        body["filter"] = {"must": must}
    for attempt in range(1, SEARCH_TRIES + 1):
        if stats is not None:
            stats["search_tries"] = attempt
        try:
            result = V.qdrant(qurl, qkey, "POST", "/points/search", body, timeout=SEARCH_TIMEOUT)["result"]
            return [(int(p["id"]), float(p["score"])) for p in result]
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == SEARCH_TRIES:
                raise Unavailable(f"Qdrant answered {exc.code}") from exc
        except OSError as exc:            # refused, reset, timed out
            if attempt == SEARCH_TRIES:
                raise Unavailable("Qdrant is unreachable") from exc
        time.sleep(0.5 * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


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
    rank = {m: k for k, (m, _) in enumerate(hits, 1)}
    for g in groups.values():
        g["hits"].sort(key=lambda m: -score[m])
        g["score"] = score[g["hits"][0]]
        g["rrf"] = sum(1 / (RRF_K + rank[m]) for m in g["hits"])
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
    # each hit with a neighbour either side; overlapping excerpts merge, so no message is shown twice
    shown = sorted({j for m in cited for j in (position[m] - 1, position[m], position[m] + 1) if 0 <= j < len(members)})
    hit_at = {position[m] for m in cited}
    for j in shown:
        if not out.quotes or j != prev + 1:
            out.quotes.append([])
        if members[j] in text:
            out.quotes[-1].append(replace(text[members[j]], hit=j in hit_at))
        prev = j
    out.quotes = [q for q in out.quotes if q]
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


MONTHS = {m: k for k, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                        "september", "october", "november", "december"), 1)}
NUMBERS = {"a": 1, "one": 1, "a couple of": 2, "a couple": 2, "two": 2, "a few": 3, "few": 3, "three": 3, "four": 4}


def _parse(query: str, members: list[str], today: datetime) -> tuple[list[str], datetime | None, datetime | None]:
    """Deterministic constraints, cheap enough for the bot: member names (whole word, case-insensitive, or a unique
    prefix of four or more letters) and dates (month names with early/mid/late, last week, N weeks/days ago,
    yesterday)."""
    q = query.lower()
    words = set(re.findall(r"[\w']+", q))
    people = [m for m in members if m.lower() in words or any(len(w) >= 4 and m.lower().startswith(w) and
                                                               sum(x.lower().startswith(w) for x in members) == 1
                                                               for w in words)]
    after = before = None
    for name, k in MONTHS.items():
        if name == "may" and not re.search(r"\b(?:in|early|mid|late|of|since|until)\s+may\b|\bmay\s+\d", q):
            continue                       # usually the verb
        if re.search(rf"\b{name[:3]}\w*\b", q) and (name in q or re.search(rf"\b{name[:3]}\b", q)):
            year = today.year if k <= today.month else today.year - 1
            start = datetime(year, k, 1, tzinfo=today.tzinfo)
            end = datetime(year + (k == 12), k % 12 + 1, 1, tzinfo=today.tzinfo)
            third = (end - start) / 3
            if "early" in q:
                end = start + third + timedelta(days=3)
            elif re.search(r"\bmid", q):
                start, end = start + third - timedelta(days=3), start + 2 * third + timedelta(days=3)
            elif "late" in q or "end of" in q:
                start = start + 2 * third - timedelta(days=3)
            after, before = start, end
    m = re.search(r"\b(a couple of|a couple|a few|few|a|one|two|three|four|\d+)\s+(week|day)s?\s+ago", q)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else NUMBERS[m.group(1)]
        unit = timedelta(weeks=1) if m.group(2) == "week" else timedelta(days=1)
        after, before = today - (n + 1.5) * unit, today - max(n - 1.5, 0) * unit
    elif "last week" in q:
        after, before = today - timedelta(days=14), today - timedelta(days=3)
    elif "yesterday" in q:
        after, before = today - timedelta(days=2), today
    return people, after, before


@dataclass
class Hints:
    people: list[str]
    after: datetime | None
    before: datetime | None
    applied: bool = False          # set by recall(): False when narrowing would have left nothing

    def __bool__(self) -> bool:
        return bool(self.people or self.after or self.before)

    def describe(self) -> str:
        parts = [", ".join(self.people)] if self.people else []
        if self.after or self.before:
            parts.append(" to ".join(d.strftime("%d %b") for d in (self.after, self.before) if d))
        return "; ".join(parts)


def hints(query: str, members: list[str], now: datetime) -> Hints:
    return Hints(*_parse(query, members, now))


async def narrow(conn: psycopg.AsyncConnection, groups: list[dict], h: Hints) -> list[dict]:
    """Groups whose conversation has every named person and overlaps the window."""
    convs = list({g["conversation"] for g in groups})
    rows = await (await conn.execute(
        "SELECT a.conversation_id, array_agg(DISTINCT lower(u.display_name)), min(m.created_at), max(m.created_at)"
        " FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id JOIN v_members u ON u.id = m.author_id"
        " WHERE a.conversation_id = ANY(%s) GROUP BY 1", (convs,))).fetchall()
    info = {c: (set(names), lo, hi) for c, names, lo, hi in rows}
    want = {p.lower() for p in h.people}
    return [g for g in groups if g["conversation"] in info and want <= info[g["conversation"]][0]
            and (h.after is None or info[g["conversation"]][2] >= h.after)
            and (h.before is None or info[g["conversation"]][1] < h.before + timedelta(days=1))]


RERANK_CANDIDATES = 100      # gte reads 100 and passes its best 30 to the model; without gte the service reads 30
RRF_K = 60


def window(groups: list[dict]) -> list[dict]:
    """The candidates the reranker reads: the production order (best single hit) and reciprocal rank fusion over
    each conversation's hits, taken in turn without repeats. The best single hit keeps exact quotations on top; the
    fusion holds up as the archive grows (experiments/recall_eval/depth.py: candidate recall at 30 for who and when
    questions 0.60 to 0.73, the admins' missed incident at rank 5 instead of 24)."""
    fused = sorted(groups, key=lambda g: -g.get("rrf", 0.0))
    out, seen = [], set()
    for pair in zip(groups, fused):
        for g in pair:
            if id(g) not in seen:
                seen.add(id(g))
                out.append(g)
    return out[:RERANK_CANDIDATES]


async def rerank(url: str, token: str, query: str, groups: list[dict], timeout: float) -> tuple[list[dict], str]:
    """Contextual reranking (analysis/rerank.py on the GPU host) of the top candidates. It sends `window(groups)`
    and gets back an order over what it sent (the service may read fewer); what the order leaves out follows in the
    production order, then the rest. Returns (groups, outcome): on any failure the groups come back in their own
    order, so /recall never depends on it. The outcome is "reranked" (both stages), "reranked by the small model"
    (gte only: the model was not loaded, busy or out of time) or "fallback (reason)", the reason one of: model not
    loaded, model busy (other work is using it), service busy (two queries already), budget exceeded, timed out,
    unreachable, bad reply, HTTP <status>."""
    head = window(groups)
    body = {"query": query, "candidates": [{"conversation": g["conversation"], "hits": g["hits"][:2]} for g in head]}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.post(f"{url.rstrip('/')}/rerank", json=body,
                              headers={"Authorization": f"Bearer {token}"}) as r:
                if r.status != 200:
                    try:
                        error = str((await r.json()).get("error", ""))
                    except (aiohttp.ClientError, ValueError, AttributeError):
                        error = ""
                    reason = {"model not loaded": "model not loaded", "model busy": "model busy",
                              "busy": "service busy", "budget exceeded": "budget exceeded"}.get(error)
                    return groups, f"fallback ({reason or f'HTTP {r.status}'})"
                reply = await r.json()
                order, stages = reply["order"], str(reply.get("stages", ""))
    except asyncio.TimeoutError:
        return groups, "fallback (timed out)"
    except aiohttp.ClientError:
        return groups, "fallback (unreachable)"
    except (KeyError, ValueError, TypeError, AttributeError):
        return groups, "fallback (bad reply)"
    if (not isinstance(order, list) or not order or not all(type(i) is int and 0 <= i < len(head) for i in order)
            or len(set(order)) != len(order)):
        return groups, "fallback (bad reply)"
    ranked = [head[i] for i in order]
    chosen = {id(g) for g in ranked}
    return (ranked + [g for g in groups if id(g) not in chosen],
            "reranked" if "model" in stages else "reranked by the small model")


async def recall(conn: psycopg.AsyncConnection, vector: list[float], qurl: str, qkey: str, granularity: str,
                 channel: int | None, since: datetime | None, until: datetime | None,
                 hint: Hints | None = None, reranker=None, stats: dict | None = None) -> list[Card]:
    """`reranker`, when given, is an async function of the groups returning (groups, outcome) (see `rerank`).
    `stats`, when given, collects counts and timings for the metrics log (never the query)."""
    containers = await containers_of(conn, channel) if channel else None
    hits = await asyncio.to_thread(search, qurl, qkey, vector, containers, since, until, stats)
    groups = await group(conn, hits, granularity)
    if stats is not None:
        stats["candidates"] = len(groups)
    if hint:
        narrowed = await narrow(conn, groups, hint)
        hint.applied = bool(narrowed)
        groups = narrowed or groups
    if reranker and groups:
        t0 = time.monotonic()
        groups, outcome = await reranker(groups)
        if stats is not None:
            stats.update(rerank=outcome, rerank_seconds=round(time.monotonic() - t0, 2))
    cards = []
    for g in groups:
        c = await card(conn, g)
        if c:
            cards.append(c)
        if len(cards) == RESULTS:
            break
    return cards


async def coverage(conn: psycopg.AsyncConnection) -> tuple[int, int]:
    """(containers being analysed, containers with visible messages). Both count only containers with visible messages,
    so a channel that left scope or emptied does not make the first exceed the second."""
    return tuple(await (await conn.execute(
        "WITH v AS (SELECT DISTINCT channel_id FROM v_messages)"
        " SELECT (SELECT count(*) FROM analysis.containers c JOIN v ON v.channel_id = c.container_id),"
        " (SELECT count(*) FROM v)")).fetchone())


def jump(guild: int, channel: int, message: int) -> str:
    return f"https://discord.com/channels/{guild}/{channel}/{message}"
