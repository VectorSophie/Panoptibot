"""Assignment runs against the analysis store (spec 2, sections 6.2, 6.6 and 6.7). Runs as panoptibot_analysis.

- stream: assign a container's messages after its cursor, one message per transaction (crash-safe, resumable);
- reconcile: messages of the last 30 days that arrived late or were edited, reassigned one at a time in context;
- rebuild: reassign a range from scratch; new clusters inherit the old ids they mostly overlap, lineage records the
  rest, and assignments pinned by corrections stay where they are.
Reads only v_messages and v_members. Counts and ids only in its output.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from panoptibot.analysis import assign as A
from panoptibot.analysis.assign import Decision, Msg, State

RECONCILE_DAYS = 30
REASON_DAYS = 30

MSG_SQL = """SELECT m.id, m.channel_id, m.author_id, u.display_name AS author_name, m.created_at,
                    COALESCE(m.content, '') AS text,
                    (jsonb_array_length(m.attachment_meta) > 0 OR cardinality(m.sticker_ids) > 0) AS has_media,
                    m.reply_to_id, m.mention_ids
             FROM v_messages m JOIN v_members u ON u.id = m.author_id"""


def _msg(row: tuple) -> Msg:
    return Msg(id=row[0], container_id=row[1], author_id=row[2], author_name=row[3], at=row[4], text=row[5],
               has_media=bool(row[6]), reply_to_id=row[7], mention_ids=tuple(row[8] or ()))


@dataclass(slots=True)
class Tally:
    counts: Counter = field(default_factory=Counter)

    def decision(self, d: Decision, written: bool) -> None:
        if not written:
            self.counts["skipped_invisible"] += 1
            return
        self.counts["assigned"] += 1
        self.counts[f"decision_{d.decision}"] += 1
        for f in d.flags:
            self.counts[f"flag_{f}"] += 1
        if d.evidence.get("historical"):
            self.counts["joined_earlier_dialogue"] += 1


async def names(conn: psycopg.AsyncConnection) -> dict[int, str]:
    return dict(await (await conn.execute("SELECT id, display_name FROM v_members")).fetchall())


async def messages(conn: psycopg.AsyncConnection, container: int, *, after: int | None, until: datetime | None = None,
                   limit: int | None = None) -> list[Msg]:
    rows = await (await conn.execute(
        MSG_SQL + " WHERE m.channel_id = %s AND m.id > %s AND (%s::timestamptz IS NULL OR m.created_at < %s)"
        " ORDER BY m.id LIMIT %s", (container, after or 0, until, until, limit))).fetchall()
    return [_msg(r) for r in rows]


async def _add_conversations(conn: psycopg.AsyncConnection, state: State, keys: list[int], before: int) -> None:
    """Load the last MAX_PER_DIALOGUE visible members (older than `before`) and the participants of conversations."""
    keys = [k for k in keys if k not in state.members]
    if not keys:
        return
    rows = await (await conn.execute(
        "SELECT conversation_id, r.* FROM (SELECT a.conversation_id, m.id, row_number() OVER"
        " (PARTITION BY a.conversation_id ORDER BY m.created_at DESC, m.id DESC) AS n"
        " FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
        " WHERE a.conversation_id = ANY(%s) AND m.id < %s) x"
        " JOIN LATERAL (" + MSG_SQL + " WHERE m.id = x.id) r ON true WHERE x.n <= %s ORDER BY r.created_at, r.id",
        (keys, before, A.MAX_PER_DIALOGUE))).fetchall()
    for row in rows:
        state.add(_msg(row[1:]), row[0], recent=False)
    seen = await (await conn.execute(
        "SELECT a.conversation_id, m.author_id, max(m.created_at) FROM analysis.assignments a"
        " JOIN v_messages m ON m.id = a.message_id WHERE a.conversation_id = ANY(%s) AND m.id < %s GROUP BY 1, 2",
        (keys, before))).fetchall()
    for key, author, at in seen:
        if key in state.members:
            state.seen.setdefault(key, {})[author] = at


async def load_state(conn: psycopg.AsyncConnection, container: int, before: int, at: datetime,
                     pinned_from: int | None = None) -> State:
    """Assigner state just before message id `before`: the previous W_PREV assigned messages, their conversations,
    and the conversations active in the MEMORY_DAYS before `at`. Assignments pinned by corrections at or after
    `pinned_from` are loaded as fixed."""
    state = State()
    recent = await (await conn.execute(
        "SELECT a.conversation_id, r.* FROM (" + MSG_SQL + " WHERE m.channel_id = %s AND m.id < %s"
        " ORDER BY m.id DESC LIMIT %s) r JOIN analysis.assignments a ON a.message_id = r.id ORDER BY r.id",
        (container, before, A.W_PREV))).fetchall()
    active = [k for (k,) in await (await conn.execute(
        "SELECT DISTINCT a.conversation_id FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
        " WHERE m.channel_id = %s AND m.id < %s AND m.created_at >= %s",
        (container, before, at - timedelta(days=A.MEMORY_DAYS)))).fetchall()]
    await _add_conversations(conn, state, sorted({r[0] for r in recent} | set(active)), before)
    state.recent = [_msg(r[1:]) for r in recent]
    for r in recent:
        state.conv_of[r[1]] = r[0]
    ambient = await (await conn.execute(
        "SELECT conversation_id, min(message_id) FROM analysis.assignments WHERE conversation_id = ANY(%s)"
        " GROUP BY 1 HAVING count(*) = 1 AND bool_and(decision = 'ambient')", (list(state.members),))).fetchall()
    state.ambient_seed = dict(ambient)
    if pinned_from is not None:
        state.pinned = dict(await (await conn.execute(
            "SELECT a.message_id, a.conversation_id FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
            " WHERE m.channel_id = %s AND a.message_id >= %s AND a.pinned_by IS NOT NULL",
            (container, pinned_from))).fetchall())
    return state


async def ensure_parent(conn: psycopg.AsyncConnection, state: State, m: Msg) -> Msg | None:
    """The explicit reply parent of `m`, with its conversation loaded into `state` (any age)."""
    if m.reply_to_id is None:
        return None
    row = await (await conn.execute(
        "SELECT a.conversation_id, r.* FROM (" + MSG_SQL + " WHERE m.id = %s) r"
        " LEFT JOIN analysis.assignments a ON a.message_id = r.id", (m.reply_to_id,))).fetchone()
    if row is None:
        return None
    parent = _msg(row[1:])
    if row[0] is not None and parent.id not in state.conv_of:
        await _add_conversations(conn, state, [row[0]], m.id)
        state.conv_of[parent.id] = row[0]
    return parent


async def write(conn: psycopg.AsyncConnection, run_id: int, state: State, d: Decision, *,
                cursor_container: int | None = None) -> bool:
    """One decision in one transaction. Returns False when the insert guard skipped it (message no longer visible)."""
    async with conn.transaction():
        if d.conversation < 0:
            cid = (await (await conn.execute(
                "INSERT INTO analysis.conversations (container_id, run_id) VALUES (%s, %s) RETURNING id",
                (state.members[d.conversation][-1].container_id, run_id))).fetchone())[0]
            state.rename(d.conversation, cid)
            d.conversation = cid
        if d.seed_no_longer_ambient is not None:
            await conn.execute("UPDATE analysis.assignments SET decision = 'new' WHERE message_id = %s"
                               " AND decision = 'ambient'", (d.seed_no_longer_ambient,))
        cur = await conn.execute(
            "INSERT INTO analysis.assignments (message_id, conversation_id, decision, evidence, flags, reason, run_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (message_id) DO UPDATE SET"
            " conversation_id = EXCLUDED.conversation_id, decision = EXCLUDED.decision, evidence = EXCLUDED.evidence,"
            " flags = EXCLUDED.flags, reason = EXCLUDED.reason, run_id = EXCLUDED.run_id, stale = false,"
            " assigned_at = now() WHERE analysis.assignments.pinned_by IS NULL",
            (d.message_id, d.conversation, d.decision, Jsonb(d.evidence), d.flags, d.reason or None, run_id))
        if cursor_container is not None:
            await conn.execute(
                "UPDATE analysis.containers SET assigned_through = GREATEST(assigned_through, %s), last_run_id = %s,"
                " updated_at = now() WHERE container_id = %s", (d.message_id, run_id, cursor_container))
        return cur.rowcount == 1 or bool(d.evidence.get("pinned"))


async def stream(conn: psycopg.AsyncConnection, model: A.JsonModel, run_id: int, container: int, tally: Tally, *,
                 until: datetime | None = None, deadline: float | None = None) -> bool:
    """Assign the container's messages after its cursor (up to `until`). Returns True when it reached the end,
    False when it stopped at `deadline` (monotonic seconds); the cursor makes the next run continue."""
    cursor = (await (await conn.execute("SELECT assigned_through FROM analysis.containers WHERE container_id = %s",
                                        (container,))).fetchone())[0]
    targets = await messages(conn, container, after=cursor, until=until)
    if not targets:
        return True
    lookahead = await messages(conn, container, after=targets[-1].id, limit=A.W_SUBS)
    allm = targets + lookahead
    member_names = await names(conn)
    state = await load_state(conn, container, targets[0].id, targets[0].at, pinned_from=targets[0].id)
    for i, m in enumerate(targets):
        if deadline is not None and time.monotonic() > deadline:
            return False
        parent = await ensure_parent(conn, state, m)
        d = await A.assign(model, state, m, allm[i + 1:i + 1 + A.W_SUBS], member_names, parent)
        tally.decision(d, await write(conn, run_id, state, d, cursor_container=container))
    return True


async def start_container(conn: psycopg.AsyncConnection, container: int, since: datetime) -> None:
    """Begin assigning a container at `since` (cold: nothing before it is assigned). No-op if already started."""
    await conn.execute(
        "INSERT INTO analysis.containers (container_id, assigned_through) VALUES (%s,"
        " COALESCE((SELECT max(id) FROM v_messages WHERE channel_id = %s AND created_at < %s), 0))"
        " ON CONFLICT (container_id) DO NOTHING", (container, container, since))


async def reconcile(conn: psycopg.AsyncConnection, model: A.JsonModel, run_id: int, tally: Tally) -> None:
    """Late arrivals (visible, unassigned, behind the cursor) and edited (stale) assignments of the last 30 days:
    each is reassigned in its own context; other messages keep their assignments."""
    rows = await (await conn.execute(
        "SELECT m.id, m.channel_id, a.message_id IS NOT NULL FROM v_messages m"
        " JOIN analysis.containers c ON c.container_id = m.channel_id"
        " LEFT JOIN analysis.assignments a ON a.message_id = m.id"
        " WHERE m.created_at > now() - %s * interval '1 day' AND m.id <= c.assigned_through"
        " AND (a.message_id IS NULL OR (a.stale AND a.pinned_by IS NULL)) ORDER BY m.id",
        (RECONCILE_DAYS,))).fetchall()
    member_names = await names(conn)
    for mid, container, was_assigned in rows:
        target = (await messages(conn, container, after=mid - 1, limit=1))
        if not target or target[0].id != mid:
            continue
        m = target[0]
        state = await load_state(conn, container, mid, m.at)
        parent = await ensure_parent(conn, state, m)
        subsequent = await messages(conn, container, after=mid, limit=A.W_SUBS)
        d = await A.assign(model, state, m, subsequent, member_names, parent)
        d.seed_no_longer_ambient = None  # a single update does not rewrite its neighbours
        tally.counts["reconciled_stale" if was_assigned else "reconciled_late"] += 1
        tally.decision(d, await write(conn, run_id, state, d))


def match_ids(new: dict[int, int], old: dict[int, int], pinned: frozenset[int] = frozenset()) -> dict[int, int]:
    """Rebuild identity: new cluster key -> inherited old conversation id. A cluster inherits the old conversation it
    overlaps most when they share more than half of either (within the rebuilt range); greatest overlap first, each
    old id at most once, and never an id the model chose for an unpinned message (a context conversation it joined).
    Pinned messages keep their conversation and do not block it."""
    used = {k for mid, k in new.items() if k > 0 and mid not in pinned}
    new_sets: dict[int, set[int]] = {}
    old_sets: dict[int, set[int]] = {}
    for mid, k in new.items():
        new_sets.setdefault(k, set()).add(mid)
    for mid, k in old.items():
        old_sets.setdefault(k, set()).add(mid)
    pairs = sorted(((len(ns & os_), nk, ok) for nk, ns in new_sets.items() if nk < 0
                    for ok, os_ in old_sets.items() if ok not in used and ns & os_), key=lambda p: (-p[0], p[1], p[2]))
    out: dict[int, int] = {}
    for overlap, nk, ok in pairs:
        if nk in out or ok in out.values():
            continue
        if overlap * 2 > len(new_sets[nk]) or overlap * 2 > len(old_sets[ok]):
            out[nk] = ok
    return out


async def rebuild(conn: psycopg.AsyncConnection, model: A.JsonModel, run_id: int, container: int, since: datetime,
                  until: datetime, tally: Tally) -> dict[str, int]:
    """Reassign [since, until) of a container from scratch, keeping identity, lineage and pinned assignments."""
    first = await (await conn.execute("SELECT max(id) FROM v_messages WHERE channel_id = %s AND created_at < %s",
                                      (container, since))).fetchone()
    targets = await messages(conn, container, after=first[0], until=until)
    if not targets:
        return {}
    lookahead = await messages(conn, container, after=targets[-1].id, limit=A.W_SUBS)
    allm = targets + lookahead
    ids = [m.id for m in targets]
    old = dict(await (await conn.execute(
        "SELECT message_id, conversation_id FROM analysis.assignments WHERE message_id = ANY(%s)", (ids,))).fetchall())
    member_names = await names(conn)
    state = await load_state(conn, container, targets[0].id, targets[0].at, pinned_from=targets[0].id)
    decisions: list[Decision] = []
    for i, m in enumerate(targets):
        parent = await ensure_parent(conn, state, m)
        decisions.append(await A.assign(model, state, m, allm[i + 1:i + 1 + A.W_SUBS], member_names, parent))
    new = {d.message_id: d.conversation for d in decisions}
    inherit = match_ids(new, old, frozenset(d.message_id for d in decisions if d.evidence.get("pinned")))
    stats = Counter()
    async with conn.transaction():
        visible = set(await _lock(conn, ids))
        await conn.execute("DELETE FROM analysis.assignments WHERE message_id = ANY(%s) AND pinned_by IS NULL", (ids,))
        real: dict[int, int] = dict(inherit)
        for d in decisions:
            k = d.conversation
            if k < 0 and k not in real:
                real[k] = (await (await conn.execute(
                    "INSERT INTO analysis.conversations (container_id, run_id) VALUES (%s, %s) RETURNING id",
                    (container, run_id))).fetchone())[0]
                stats["new_conversations"] += 1
            cid = real.get(k, k)
            if d.evidence.get("pinned") or d.message_id not in visible:
                tally.decision(d, d.message_id in visible)
                continue
            await conn.execute(
                "INSERT INTO analysis.assignments (message_id, conversation_id, decision, evidence, flags, reason, run_id)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (d.message_id, cid, d.decision, Jsonb(d.evidence), d.flags, d.reason or None, run_id))
            tally.decision(d, True)
        stats["inherited_ids"] = len(inherit)
        # lineage: every old conversation that lost members to a different conversation
        moved = Counter((old[mid], real.get(new[mid], new[mid])) for mid in ids if mid in old)
        for (o, n), _count in moved.items():
            if o != n:
                await conn.execute(
                    "INSERT INTO analysis.lineage (conversation_id, predecessor_id, kind, run_id)"
                    " VALUES (%s, %s, 'rebuild', %s) ON CONFLICT DO NOTHING", (n, o, run_id))
                stats["lineage_rows"] += 1
        retired = await conn.execute(
            "UPDATE analysis.conversations c SET status = 'retired', updated_at = now(), run_id = %s"
            " WHERE c.id = ANY(%s) AND c.status = 'active'"
            " AND NOT EXISTS (SELECT 1 FROM analysis.assignments a WHERE a.conversation_id = c.id)",
            (run_id, list(set(old.values()))))
        stats["retired"] = retired.rowcount
        await conn.execute("UPDATE analysis.conversations SET text_stale = true, updated_at = now()"
                           " WHERE id = ANY(%s)", (list(set(real.values()) | set(old.values())),))
    return dict(stats)


async def _lock(conn: psycopg.AsyncConnection, ids: list[int]) -> list[int]:
    return list((await (await conn.execute("SELECT analysis.lock_sources(%s::bigint[])", (ids,))).fetchone())[0])


async def housekeeping(conn: psycopg.AsyncConnection, run_id: int) -> dict[str, int]:
    """Reasons expire after 30 days; conversations this run created but never filled (a guard skip) are removed."""
    r1 = await conn.execute("UPDATE analysis.assignments SET reason = NULL WHERE reason IS NOT NULL"
                            " AND assigned_at < now() - %s * interval '1 day'", (REASON_DAYS,))
    r2 = await conn.execute("UPDATE analysis.audits SET reason = NULL WHERE reason IS NOT NULL"
                            " AND created_at < now() - %s * interval '1 day'", (REASON_DAYS,))
    r3 = await conn.execute(
        "DELETE FROM analysis.conversations c WHERE c.run_id = %s AND NOT EXISTS"
        " (SELECT 1 FROM analysis.assignments a WHERE a.conversation_id = c.id)"
        " AND NOT EXISTS (SELECT 1 FROM analysis.lineage l WHERE c.id IN (l.conversation_id, l.predecessor_id))",
        (run_id,))
    return {"reasons_expired": r1.rowcount + r2.rowcount, "empty_conversations_removed": r3.rowcount}


def run_config(model_name: str, endpoint_kind: str = "llama-swap") -> dict[str, Any]:
    return {
        "assign": {"model": model_name, "revision": MODEL_REVISIONS.get(model_name, "unknown"), "serving": endpoint_kind,
                   "thinking": True, "temperature": 0, "prompt_sha": A.PROMPT_SHA, "w_prev": A.W_PREV,
                   "w_subs": A.W_SUBS, "max_per_dialogue": A.MAX_PER_DIALOGUE, "memory_days": A.MEMORY_DAYS,
                   "memory_k": {"participant": A.MEMORY_PARTICIPANT_K, "recency": A.MEMORY_RECENCY_K},
                   "retries": A.RETRIES},
        "reconcile_days": RECONCILE_DAYS, "reason_days": REASON_DAYS,
    }


MODEL_REVISIONS = {"Qwen4-35B-A3B": "Qwen/Qwen4-35B-A3B-FP8@7e689cc8", "GLM-5.3-Flash": "GLM-5.3-Flash NVFP4 (glm53-spark-tp2)"}
