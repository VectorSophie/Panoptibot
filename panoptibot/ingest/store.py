from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.types.json import Jsonb

from panoptibot.ingest.facts import DISCORD_EPOCH_MS, AuthorFacts, ChannelFacts, MessageFacts
from panoptibot.scope.policy import Scope, channel_in_scope, content_state_for

PURGE = "content = NULL, raw = NULL"
# Incoming row is at least as new as the stored one (an unedited version is the oldest).
FRESH = "COALESCE(EXCLUDED.edited_at >= messages.edited_at, messages.edited_at IS NULL)"
# Take the incoming content: fresh, and not a closed gate's 'pending' over stored content.
TAKE = f"({FRESH} AND NOT (EXCLUDED.content_state = 'pending' AND messages.content_state = 'stored'))"


async def upsert_channel(conn: psycopg.AsyncConnection, ch: ChannelFacts, *, in_scope: bool) -> None:
    await conn.execute(
        """INSERT INTO channels (id, name, kind, parent_id, category_id, in_scope, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, now())
           ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, kind = EXCLUDED.kind,
             parent_id = EXCLUDED.parent_id, category_id = EXCLUDED.category_id,
             in_scope = EXCLUDED.in_scope, updated_at = now()""",
        (ch.id, ch.name, ch.kind, ch.parent_id, ch.category_id, in_scope),
    )


async def upsert_member(
    conn: psycopg.AsyncConnection, author: AuthorFacts, *, joined_at: datetime | None = None
) -> None:
    await conn.execute(
        """INSERT INTO members (id, display_name, is_bot, joined_at, updated_at)
           VALUES (%s, %s, %s, %s, now())
           ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name,
             is_bot = EXCLUDED.is_bot, joined_at = COALESCE(EXCLUDED.joined_at, members.joined_at),
             updated_at = now()""",
        (author.id, author.display_name, author.is_bot, joined_at),
    )


async def set_member_left(conn: psycopg.AsyncConnection, user_id: int, left_at: datetime | None) -> None:
    await conn.execute("UPDATE members SET left_at = %s WHERE id = %s", (left_at, user_id))


async def _opted_out(conn: psycopg.AsyncConnection, user_id: int) -> bool:
    row = await (
        await conn.execute(
            "SELECT opted_out_at IS NOT NULL FROM members WHERE id = %s FOR SHARE", (user_id,)
        )
    ).fetchone()
    return bool(row and row[0])


async def upsert_message(
    conn: psycopg.AsyncConnection,
    m: MessageFacts,
    *,
    gate_open: bool,
    source: str,
    verified_at: datetime | None = None,
) -> None:
    # The member row stays locked until commit, so set_opt_out (which updates that row in its own
    # transaction) cannot commit between the opt-out check and the insert.
    async with conn.transaction():
        await upsert_member(conn, m.author)
        state = content_state_for(
            gate_open=gate_open,
            author_is_bot=m.author.is_bot,
            author_opted_out=await _opted_out(conn, m.author.id),
        )
        keep = state == "stored"
        # Deleted rows never change. 'withheld' (opt-out, bot) always wins. A stale replay never
        # reverts an edit, and a closed gate never downgrades already-stored content.
        await conn.execute(
            f"""INSERT INTO messages (id, channel_id, author_id, created_at, edited_at, reply_to_id,
                 mention_ids, attachment_meta, sticker_ids, content, content_state, raw, source, verified_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s::bigint[], %s, %s::bigint[], %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET
                 edited_at = CASE WHEN {FRESH} THEN EXCLUDED.edited_at ELSE messages.edited_at END,
                 mention_ids = CASE WHEN {FRESH} THEN EXCLUDED.mention_ids ELSE messages.mention_ids END,
                 attachment_meta = CASE WHEN {FRESH} THEN EXCLUDED.attachment_meta
                                        ELSE messages.attachment_meta END,
                 sticker_ids = CASE WHEN {FRESH} THEN EXCLUDED.sticker_ids ELSE messages.sticker_ids END,
                 content = CASE WHEN EXCLUDED.content_state = 'withheld' THEN NULL
                                WHEN {TAKE} THEN EXCLUDED.content ELSE messages.content END,
                 raw = CASE WHEN EXCLUDED.content_state = 'withheld' THEN NULL
                            WHEN {TAKE} THEN EXCLUDED.raw ELSE messages.raw END,
                 content_state = CASE WHEN EXCLUDED.content_state = 'withheld' THEN 'withheld'
                                      WHEN {TAKE} THEN EXCLUDED.content_state
                                      ELSE messages.content_state END,
                 verified_at = COALESCE(EXCLUDED.verified_at, messages.verified_at)
               WHERE messages.deleted_at IS NULL""",
            (
                m.id, m.channel_id, m.author.id, m.created_at, m.edited_at, m.reply_to_id,
                list(m.mention_ids), Jsonb(list(m.attachment_meta)), list(m.sticker_ids),
                m.content if keep else None, state, Jsonb(m.raw) if keep else None, source, verified_at,
            ),
        )


async def mark_deleted(conn: psycopg.AsyncConnection, message_id: int, *, at: datetime) -> None:
    """Deletion is final. A delete seen before its create leaves a tombstone row (channel and
    author unknown, so 0; created_at from the snowflake) that a later create cannot fill."""
    await conn.execute(
        f"""INSERT INTO messages (id, channel_id, author_id, created_at, deleted_at, content_state, source)
           VALUES (%s, 0, 0, to_timestamp(((%s::bigint >> 22) + {DISCORD_EPOCH_MS}) / 1000.0), %s,
                   'deleted', 'live')
           ON CONFLICT (id) DO UPDATE SET deleted_at = EXCLUDED.deleted_at, content_state = 'deleted', {PURGE}
           WHERE messages.deleted_at IS NULL""",
        (message_id, message_id, at),
    )


async def mark_unseen_deleted(
    conn: psycopg.AsyncConnection, channel_id: int, seen_ids: list[int], *, before_id: int, at: datetime
) -> int:
    """Mark rows in the window `id < before_id` that are not in `seen_ids` as deleted. Deletion is
    final, so pass only a window that was fetched completely: an empty `seen_ids` marks every row
    in the window deleted."""
    cur = await conn.execute(
        f"UPDATE messages SET deleted_at = %s, content_state = 'deleted', {PURGE}"
        " WHERE channel_id = %s AND id < %s AND deleted_at IS NULL AND id <> ALL(%s::bigint[])",
        (at, channel_id, before_id, seen_ids),
    )
    return cur.rowcount


async def mark_channel_deleted(conn: psycopg.AsyncConnection, channel_id: int, *, at: datetime) -> int:
    """Discord told us the channel was deleted (an explicit event, not an absence), so every message
    in it and in its child threads is deleted and its content purged. Archived threads get no event
    of their own, hence the parent_id sweep. The channels are also marked out of scope."""
    ids = [
        row[0]
        for row in await (
            await conn.execute("SELECT id FROM channels WHERE id = %s OR parent_id = %s", (channel_id, channel_id))
        ).fetchall()
    ] + [channel_id]
    await conn.execute("UPDATE channels SET in_scope = false WHERE id = ANY(%s::bigint[])", (ids,))
    cur = await conn.execute(
        f"UPDATE messages SET deleted_at = %s, content_state = 'deleted', {PURGE}"
        " WHERE channel_id = ANY(%s::bigint[]) AND deleted_at IS NULL",
        (at, ids),
    )
    return cur.rowcount


async def add_reaction(
    conn: psycopg.AsyncConnection,
    message_id: int,
    user: AuthorFacts,
    emoji: str,
    *,
    reacted_at: datetime | None,
    source: str,
) -> None:
    # Only a newer live add revives a removed reaction. A backfill never does: its user list may
    # predate a live removal.
    await upsert_member(conn, user)
    await conn.execute(
        """INSERT INTO reactions (message_id, user_id, emoji, reacted_at, source)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (message_id, user_id, emoji) DO UPDATE SET
             removed_at = CASE WHEN EXCLUDED.source = 'live' AND EXCLUDED.reacted_at >= reactions.removed_at
                               THEN NULL ELSE reactions.removed_at END,
             reacted_at = COALESCE(reactions.reacted_at, EXCLUDED.reacted_at)""",
        (message_id, user.id, emoji, reacted_at, source),
    )


async def remove_reaction(
    conn: psycopg.AsyncConnection, message_id: int, user_id: int, emoji: str, *, at: datetime
) -> None:
    await conn.execute(
        "UPDATE reactions SET removed_at = %s"
        " WHERE message_id = %s AND user_id = %s AND emoji = %s AND removed_at IS NULL",
        (at, message_id, user_id, emoji),
    )


async def clear_reactions(
    conn: psycopg.AsyncConnection, message_id: int, *, emoji: str | None, at: datetime
) -> None:
    await conn.execute(
        "UPDATE reactions SET removed_at = %s WHERE message_id = %s AND removed_at IS NULL"
        " AND (%s::text IS NULL OR emoji = %s)",
        (at, message_id, emoji, emoji),
    )


async def sync_reaction_users(
    conn: psycopg.AsyncConnection, message_id: int, emoji: str, users: list[AuthorFacts], *, at: datetime
) -> None:
    """`at` should be taken before `users` was fetched: live reactions added at or after it are
    kept. Removed reactions are not revived (see add_reaction)."""
    async with conn.transaction():
        for user in users:
            await add_reaction(conn, message_id, user, emoji, reacted_at=None, source="backfill")
        await conn.execute(
            "UPDATE reactions SET removed_at = %s WHERE message_id = %s AND emoji = %s"
            " AND removed_at IS NULL AND user_id <> ALL(%s::bigint[])"
            " AND (reacted_at IS NULL OR reacted_at < %s)",
            (at, message_id, emoji, [user.id for user in users], at),
        )


async def active_reaction_counts(conn: psycopg.AsyncConnection, message_id: int) -> dict[str, int]:
    rows = await (
        await conn.execute(
            "SELECT emoji, count(*) FROM reactions WHERE message_id = %s AND removed_at IS NULL"
            " GROUP BY emoji",
            (message_id,),
        )
    ).fetchall()
    return {emoji: int(count) for emoji, count in rows}


async def set_opt_out(
    conn: psycopg.AsyncConnection, user: AuthorFacts, opted_out: bool, *, at: datetime
) -> int:
    async with conn.transaction():
        await upsert_member(conn, user)
        await conn.execute(
            "UPDATE members SET opted_out_at = %s WHERE id = %s", (at if opted_out else None, user.id)
        )
        if not opted_out:
            return 0
        cur = await conn.execute(
            f"UPDATE messages SET content_state = 'withheld', {PURGE}"
            " WHERE author_id = %s AND content_state IN ('stored', 'pending')",
            (user.id,),
        )
        return cur.rowcount


async def apply_channel_scope(conn: psycopg.AsyncConnection, scope: Scope) -> int:
    """Recompute in_scope from scope.toml + stored channel metadata, and purge anything that
    left scope. Never depends on whether Discord currently returns a channel."""
    async with conn.transaction():
        rows = await (await conn.execute("SELECT id, parent_id, category_id FROM channels")).fetchall()
        out = [
            cid
            for cid, parent_id, category_id in rows
            if not channel_in_scope(scope, channel_id=cid, parent_id=parent_id, category_id=category_id)
        ]
        await conn.execute("UPDATE channels SET in_scope = (id <> ALL(%s::bigint[]))", (out,))
        await conn.execute(
            "DELETE FROM reactions WHERE message_id IN"
            " (SELECT id FROM messages WHERE channel_id = ANY(%s::bigint[]))",
            (out,),
        )
        cur = await conn.execute("DELETE FROM messages WHERE channel_id = ANY(%s::bigint[])", (out,))
        await conn.execute("DELETE FROM ingest_cursors WHERE channel_id = ANY(%s::bigint[])", (out,))
        return cur.rowcount


@dataclass(slots=True)
class Cursor:
    channel_id: int
    newest_seen_id: int | None = None
    oldest_seen_id: int | None = None
    backfill_complete: bool = False
    last_reconciled_at: datetime | None = None
    last_verified_at: datetime | None = None


async def load_cursor(conn: psycopg.AsyncConnection, channel_id: int) -> Cursor:
    row = await (
        await conn.execute(
            "SELECT newest_seen_id, oldest_seen_id, backfill_complete, last_reconciled_at,"
            " last_verified_at FROM ingest_cursors WHERE channel_id = %s",
            (channel_id,),
        )
    ).fetchone()
    return Cursor(channel_id, *row) if row else Cursor(channel_id)


async def save_cursor(conn: psycopg.AsyncConnection, c: Cursor) -> None:
    await conn.execute(
        """INSERT INTO ingest_cursors (channel_id, newest_seen_id, oldest_seen_id, backfill_complete,
             last_reconciled_at, last_verified_at) VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (channel_id) DO UPDATE SET newest_seen_id = EXCLUDED.newest_seen_id,
             oldest_seen_id = EXCLUDED.oldest_seen_id, backfill_complete = EXCLUDED.backfill_complete,
             last_reconciled_at = EXCLUDED.last_reconciled_at, last_verified_at = EXCLUDED.last_verified_at""",
        (c.channel_id, c.newest_seen_id, c.oldest_seen_id, c.backfill_complete,
         c.last_reconciled_at, c.last_verified_at),
    )
