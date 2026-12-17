"""Corrections (spec 2, section 7), bot side: admins create direct corrections and decide audit proposals. The
database function `analysis.apply_correction` does the work for both the bot and the pipeline, so a correction
applied here is reapplied identically after every run and rebuild. Runs as the owner role; no numpy or model code.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import psycopg
from psycopg.types.json import Jsonb

RELATION_KINDS = ("continues", "references", "recurring_topic")


class CorrectionError(ValueError):
    """Shown to the admin as is: says what is wrong with the request, never message content."""


def message_ids(text: str) -> list[int]:
    """Message ids from ids or jump links, separated by spaces or commas, in order and without repeats."""
    out: list[int] = []
    for token in filter(None, re.split(r"[\s,]+", text.strip())):
        if not (token.isdigit() or "/channels/" in token) or not re.search(r"\d+$", token):
            raise CorrectionError(f"not a message id or link: {token[:40]}")
        mid = int(re.search(r"(\d+)$", token).group(1))
        if mid not in out:
            out.append(mid)
    return out


async def _where(conn: psycopg.AsyncConnection, ids: list[int]) -> dict[int, tuple[int, int]]:
    """message id -> (conversation id, container id), for assigned messages that are still visible."""
    rows = await (await conn.execute(
        "SELECT a.message_id, a.conversation_id, c.container_id FROM analysis.assignments a"
        " JOIN analysis.conversations c ON c.id = a.conversation_id"
        " WHERE a.message_id = ANY(%s) AND EXISTS (SELECT 1 FROM v_messages m WHERE m.id = a.message_id)",
        (ids,))).fetchall()
    return {m: (conv, cont) for m, conv, cont in rows}


async def validate(conn: psycopg.AsyncConnection, op: str, args: dict) -> None:
    named = [v for v in args.values() if isinstance(v, int)] + [x for v in args.values() if isinstance(v, list) for x in v]
    where = await _where(conn, named)
    missing = [m for m in named if m not in where]
    if missing:
        raise CorrectionError(f"{len(missing)} message(s) are not in the analysis yet (or were deleted)")
    if op in ("merge", "relate", "unrelate"):
        if where[args["a"]][0] == where[args["b"]][0]:
            raise CorrectionError("both messages are already in the same conversation")
    if op == "merge" and where[args["a"]][1] != where[args["b"]][1]:
        raise CorrectionError("conversations belong to one channel or thread; use relate for links across channels")
    if op == "relate" and args.get("kind") not in RELATION_KINDS:
        raise CorrectionError(f"kind must be one of {', '.join(RELATION_KINDS)}")
    if op == "split":
        home = where[args["member"]][0]
        if not args["leaving"] or any(where[m][0] != home for m in args["leaving"]):
            raise CorrectionError("the leaving messages must be in the same conversation as the member")
        if args["member"] in args["leaving"]:
            raise CorrectionError("the member that stays cannot also leave")
    if op == "move":
        container = where[args["target"]][1]
        if any(where[m][1] != container for m in args["messages"]):
            raise CorrectionError("messages can only move within their channel or thread")


async def create(conn: psycopg.AsyncConnection, op: str, args: dict, author_id: int) -> tuple[int, str]:
    """Record an admin's correction as accepted and apply it; returns (id, outcome)."""
    await validate(conn, op, args)
    async with conn.transaction():
        (cid,) = await (await conn.execute(
            "INSERT INTO analysis.corrections (op, args, status, origin, author_id, decided_at, decided_by)"
            " VALUES (%s, %s, 'accepted', 'admin', %s, now(), %s) RETURNING id",
            (op, Jsonb(args), author_id, author_id))).fetchone()
        (outcome,) = await (await conn.execute("SELECT analysis.apply_correction(%s)", (cid,))).fetchone()
    return cid, outcome


async def decide(conn: psycopg.AsyncConnection, cid: int, accept: bool, admin_id: int) -> str:
    async with conn.transaction():
        row = await (await conn.execute(
            "SELECT op, args, status FROM analysis.corrections WHERE id = %s FOR UPDATE", (cid,))).fetchone()
        if row is None:
            raise CorrectionError(f"no correction {cid}")
        op, args, status = row
        if status != "proposed":
            raise CorrectionError(f"correction {cid} is already {status}")
        if accept:
            await validate(conn, op, args)
        await conn.execute("UPDATE analysis.corrections SET status = %s, decided_at = now(), decided_by = %s"
                           " WHERE id = %s", ("accepted" if accept else "rejected", admin_id, cid))
        if not accept:
            return "rejected"
        (outcome,) = await (await conn.execute("SELECT analysis.apply_correction(%s)", (cid,))).fetchone()
    return outcome


@dataclass
class Card:
    id: int
    op: str
    verdict: str | None
    reason: str | None
    title: str | None
    size: int
    moving: int
    links: list[tuple[str, int, int]]      # (label, channel id, message id)


async def pending(conn: psycopg.AsyncConnection, limit: int = 8) -> tuple[list[Card], int]:
    """Open proposals, oldest first, with what an admin needs to judge them; and how many are open in total."""
    (total,) = await (await conn.execute(
        "SELECT count(*) FROM analysis.corrections WHERE status = 'proposed'")).fetchone()
    rows = await (await conn.execute(
        "SELECT c.id, c.op, c.args, a.verdict, a.reason, a.conversation_id, a.other_id FROM analysis.corrections c"
        " LEFT JOIN analysis.audits a ON a.id = c.audit_id WHERE c.status = 'proposed' ORDER BY c.id LIMIT %s",
        (limit,))).fetchall()
    cards = []
    for cid, op, args, verdict, reason, conv, other in rows:
        info = await (await conn.execute(
            "SELECT k.title, (SELECT count(*) FROM analysis.assignments x WHERE x.conversation_id = k.id),"
            " (SELECT min(x.message_id) FROM analysis.assignments x WHERE x.conversation_id = k.id)"
            " FROM analysis.conversations k WHERE k.id = %s", (conv,))).fetchone() or (None, 0, None)
        firsts = {"conversation start": info[2]}
        if op == "split":
            firsts["first leaving message"] = min(args.get("leaving") or [0]) or None
        if op == "merge":
            firsts = {"earlier conversation": args.get("a"), "later conversation": args.get("b")}
        ids = [m for m in firsts.values() if m]
        chan = dict(await (await conn.execute(
            "SELECT id, channel_id FROM v_messages WHERE id = ANY(%s)", (ids,))).fetchall())
        cards.append(Card(cid, op, verdict, reason, info[0], info[1],
                          len(args.get("leaving") or []),
                          [(label, chan[m], m) for label, m in firsts.items() if m in chan]))
    return cards, total


def render(card: Card, guild_id: int) -> str:
    what = {"split": f"split {card.moving} of {card.size} messages into a new conversation",
            "merge": "merge two fragments into one conversation"}.get(card.op, card.op)
    links = " · ".join(f"[{label}](https://discord.com/channels/{guild_id}/{ch}/{m})" for label, ch, m in card.links)
    lines = [f"**#{card.id}** {what}", f"conversation: {card.title or 'untitled'}"]
    if card.reason:
        lines.append(f"audit: {card.verdict}, {card.reason}")
    if links:
        lines.append(links)
    return "\n".join(lines)
