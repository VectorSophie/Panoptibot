from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol

import psycopg

from panoptibot.db.database import Database
from panoptibot.ingest import store
from panoptibot.ingest.facts import ChannelFacts, FetchedMessage, snowflake_at
from panoptibot.scope.policy import Scope, channel_in_scope


log = logging.getLogger(__name__)


class HistorySource(Protocol):
    async def channels(self) -> list[ChannelFacts]: ...

    def history(
        self, channel_id: int, *, before: int | None = None, after: int | None = None
    ) -> AsyncIterator[FetchedMessage]: ...


@dataclass(slots=True)
class RunSummary:
    channels: int = 0
    ingested: int = 0
    deleted: int = 0
    failed: list[int] = field(default_factory=list)  # channel ids whose sync raised


class Reconciler:
    """Discord's history is the durable queue: backfill, catch up, and verify against it."""

    def __init__(
        self,
        db: Database,
        source: HistorySource,
        scope: Scope,
        *,
        gate_open: Callable[[], bool],
        beat: Callable[[dict[str, Any]], Awaitable[None]],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        page_size: int = 100,
        verify_every: timedelta = timedelta(days=7),
    ) -> None:
        self.db = db
        self.source = source
        self.scope = scope
        self.gate_open = gate_open
        self.beat = beat
        self.clock = clock
        self.page_size = page_size
        self.verify_every = verify_every

    def _in_scope(self, ch: ChannelFacts) -> bool:
        return channel_in_scope(
            self.scope, channel_id=ch.id, parent_id=ch.parent_id, category_id=ch.category_id
        )

    async def run_once(self, *, force_verify: bool = False) -> RunSummary:
        channels = await self.source.channels()
        async with self.db.connection() as conn:
            for ch in channels:
                await store.upsert_channel(conn, ch, in_scope=self._in_scope(ch))
            await store.apply_channel_scope(conn, self.scope)
        summary = RunSummary()
        for ch in channels:
            if self._in_scope(ch):
                try:
                    await self._sync_channel(ch.id, force_verify, summary)
                    summary.channels += 1
                except Exception:  # one channel's failure must not stop the others; cursor keeps its last saved page
                    log.exception("reconcile failed for channel %s", ch.id)
                    summary.failed.append(ch.id)
        await self.beat({"phase": "done", **asdict(summary)})
        return summary

    async def _sync_channel(self, channel_id: int, force_verify: bool, summary: RunSummary) -> None:
        async with self.db.connection() as conn:
            cursor = await store.load_cursor(conn, channel_id)
        resumed = cursor.oldest_seen_id is not None  # earlier runs already ingested some pages
        if cursor.newest_seen_id is not None:
            await self._consume(self.source.history(channel_id, after=cursor.newest_seen_id), cursor, summary)
        if not cursor.backfill_complete:
            await self._consume(self.source.history(channel_id, before=cursor.oldest_seen_id), cursor, summary)
            cursor.backfill_complete = True
            if not resumed:  # only a single-pass backfill is as good as a verify
                cursor.last_verified_at = self.clock()
        elif force_verify or (
            cursor.last_verified_at is None or self.clock() - cursor.last_verified_at >= self.verify_every
        ):
            await self._verify(channel_id, cursor, summary)
        cursor.last_reconciled_at = self.clock()
        async with self.db.connection() as conn:
            await store.save_cursor(conn, cursor)

    async def _consume(
        self,
        messages: AsyncIterator[FetchedMessage],
        cursor: store.Cursor,
        summary: RunSummary,
        *,
        verified_at: datetime | None = None,
        seen: list[int] | None = None,
    ) -> None:
        batch: list[FetchedMessage] = []
        page_at = self.clock()  # taken before the page is fetched; see _sync_reactions
        async for fetched in messages:
            batch.append(fetched)
            if seen is not None:
                seen.append(fetched.facts.id)
            if len(batch) >= self.page_size:
                await self._write(batch, cursor, summary, verified_at, page_at)
                batch = []
                page_at = self.clock()
        if batch:
            await self._write(batch, cursor, summary, verified_at, page_at)

    async def _write(
        self,
        batch: list[FetchedMessage],
        cursor: store.Cursor,
        summary: RunSummary,
        verified_at: datetime | None,
        page_at: datetime,
    ) -> None:
        async with self.db.connection() as conn:
            for fetched in batch:
                await store.upsert_message(
                    conn, fetched.facts, gate_open=self.gate_open(), source="backfill", verified_at=verified_at
                )
                await self._sync_reactions(conn, fetched, page_at)
            ids = [f.facts.id for f in batch]
            cursor.newest_seen_id = max(ids + [cursor.newest_seen_id or 0])
            cursor.oldest_seen_id = min(ids + ([cursor.oldest_seen_id] if cursor.oldest_seen_id else []))
            await store.save_cursor(conn, cursor)
        summary.ingested += len(batch)
        await self.beat({"phase": "page", "channel_id": cursor.channel_id, "ingested": summary.ingested})

    async def _sync_reactions(
        self, conn: psycopg.AsyncConnection, fetched: FetchedMessage, page_at: datetime
    ) -> None:
        """The store keeps live reactions added at or after `at`, so `at` must predate the fetch
        it describes: per-emoji user lists use a clock read just before fetch_users(), and emojis
        missing from the message use `page_at`, read before the history page was fetched."""
        stored = await store.active_reaction_counts(conn, fetched.facts.id)
        for reaction in fetched.reactions:
            if stored.get(reaction.emoji) != reaction.count:
                at = self.clock()
                users = await reaction.fetch_users()
                await store.sync_reaction_users(conn, fetched.facts.id, reaction.emoji, users, at=at)
        for emoji in stored.keys() - {r.emoji for r in fetched.reactions}:
            await store.sync_reaction_users(conn, fetched.facts.id, emoji, [], at=page_at)

    async def _verify(self, channel_id: int, cursor: store.Cursor, summary: RunSummary) -> None:
        started = self.clock()
        seen: list[int] = []
        # If iteration raises, we never reach the deletion step: a failed scan deletes nothing.
        await self._consume(self.source.history(channel_id), cursor, summary, verified_at=started, seen=seen)
        async with self.db.connection() as conn:
            summary.deleted += await store.mark_unseen_deleted(
                conn, channel_id, seen, before_id=snowflake_at(started), at=started
            )
        cursor.last_verified_at = started
