from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Awaitable, Callable
import traceback

import psycopg

from panoptibot.bot.context import ServiceContainer
from panoptibot.ingest import store
from panoptibot.ingest.discord_adapter import author_facts, channel_facts, message_facts
from panoptibot.scope.policy import channel_in_scope

Op = Callable[[psycopg.AsyncConnection], Awaitable[None]]


async def _guarded(
    services: ServiceContainer, event: str, ident: object, op: Op, wanted: Callable[[], bool] = lambda: True
) -> None:
    """Write through to Postgres; on any failure log and move on. The reconciler repairs gaps.

    `wanted` (guild/scope checks) runs inside the guard, so an unexpected error there is logged too."""
    try:
        if not wanted():
            return
        async with services.db.connection() as conn:
            await op(conn)
    except Exception as exc:
        services.logger.error(
            event,
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "id": str(ident),
                "error": str(exc),
                "traceback": traceback.format_exc(),
            },
        )


def _in_scope(services: ServiceContainer, channel: Any) -> bool:
    if channel is None:
        return False
    facts = channel_facts(channel)
    return channel_in_scope(
        services.scope, channel_id=facts.id, parent_id=facts.parent_id, category_id=facts.category_id
    )


def _our_guild(services: ServiceContainer, guild_id: int | None) -> bool:
    return guild_id == services.scope.guild_id


async def on_message(services: ServiceContainer, message: Any) -> None:
    async def op(conn: psycopg.AsyncConnection) -> None:
        await store.upsert_channel(conn, channel_facts(message.channel), in_scope=True)
        await store.upsert_message(conn, message_facts(message), gate_open=services.gate_open, source="live")

    def wanted() -> bool:
        return (
            message.guild is not None
            and _our_guild(services, message.guild.id)
            and _in_scope(services, message.channel)
        )

    await _guarded(services, "live_message_failed", message.id, op, wanted)


async def on_message_edit(services: ServiceContainer, payload: Any) -> None:
    await on_message(services, payload.message)


def _delete_wanted(services: ServiceContainer, payload: Any, channel: Any) -> bool:
    """Resolved out-of-scope channel: record nothing. Unresolved (uncached thread): tombstone anyway,
    since deleting is the privacy-safe default and a tombstone holds no content."""
    return _our_guild(services, payload.guild_id) and (channel is None or _in_scope(services, channel))


async def on_message_delete(services: ServiceContainer, payload: Any, channel: Any = None) -> None:
    now = datetime.now(UTC)
    await _guarded(services, "live_delete_failed", payload.message_id,
                   lambda conn: store.mark_deleted(conn, payload.message_id, at=now),
                   lambda: _delete_wanted(services, payload, channel))


async def on_bulk_delete(services: ServiceContainer, payload: Any, channel: Any = None) -> None:
    now = datetime.now(UTC)

    async def op(conn: psycopg.AsyncConnection) -> None:
        for message_id in payload.message_ids:
            await store.mark_deleted(conn, message_id, at=now)

    await _guarded(services, "live_bulk_delete_failed", len(payload.message_ids), op,
                   lambda: _delete_wanted(services, payload, channel))


def _reaction_wanted(services: ServiceContainer, payload: Any, channel: Any) -> bool:
    return _our_guild(services, payload.guild_id) and _in_scope(services, channel)


async def on_reaction_add(services: ServiceContainer, payload: Any, channel: Any) -> None:
    now = datetime.now(UTC)
    await _guarded(
        services, "live_reaction_add_failed", payload.message_id,
        lambda conn: store.add_reaction(conn, payload.message_id, author_facts(payload.member),
                                        str(payload.emoji), reacted_at=now, source="live"),
        lambda: _reaction_wanted(services, payload, channel) and payload.member is not None,
    )


async def on_reaction_remove(services: ServiceContainer, payload: Any, channel: Any) -> None:
    now = datetime.now(UTC)
    await _guarded(
        services, "live_reaction_remove_failed", payload.message_id,
        lambda conn: store.remove_reaction(conn, payload.message_id, payload.user_id, str(payload.emoji), at=now),
        lambda: _reaction_wanted(services, payload, channel),
    )


async def on_reaction_clear(services: ServiceContainer, payload: Any, channel: Any, emoji: str | None) -> None:
    now = datetime.now(UTC)
    await _guarded(
        services, "live_reaction_clear_failed", payload.message_id,
        lambda conn: store.clear_reactions(conn, payload.message_id, emoji=emoji, at=now),
        lambda: _reaction_wanted(services, payload, channel),
    )


async def on_channel_delete(services: ServiceContainer, guild_id: int | None, channel_id: int) -> None:
    """A deleted channel or thread sends no per-message delete events."""
    now = datetime.now(UTC)
    await _guarded(
        services, "live_channel_delete_failed", channel_id,
        lambda conn: store.mark_channel_deleted(conn, channel_id, at=now),
        lambda: _our_guild(services, guild_id),
    )


async def on_member_join(services: ServiceContainer, member: Any) -> None:
    if not _our_guild(services, member.guild.id):
        return

    async def op(conn: psycopg.AsyncConnection) -> None:
        await store.upsert_member(conn, author_facts(member), joined_at=member.joined_at)
        await store.set_member_left(conn, member.id, None)

    await _guarded(services, "live_member_join_failed", member.id, op)


async def on_member_update(services: ServiceContainer, member: Any) -> None:
    if not _our_guild(services, member.guild.id):
        return
    await _guarded(services, "live_member_update_failed", member.id,
                   lambda conn: store.upsert_member(conn, author_facts(member), joined_at=member.joined_at))


async def on_member_remove(services: ServiceContainer, payload: Any) -> None:
    if not _our_guild(services, payload.guild_id):
        return
    now = datetime.now(UTC)
    await _guarded(services, "live_member_remove_failed", payload.user.id,
                   lambda conn: store.set_member_left(conn, payload.user.id, now))
