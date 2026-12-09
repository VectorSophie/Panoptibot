from datetime import UTC, datetime, timedelta
from unittest import mock
import asyncio
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import CHANNEL, make_author, make_message, make_scope
from panoptibot.ingest.facts import ChannelFacts
from panoptibot.ingest import store

NOW = datetime(2026, 12, 9, tzinfo=UTC)


class FailOn:
    """Connection proxy whose execute raises on the first query containing `needle`."""

    def __init__(self, conn: psycopg.AsyncConnection, needle: str) -> None:
        self._conn, self._needle = conn, needle

    def __getattr__(self, name: str) -> object:
        return getattr(self._conn, name)

    async def execute(self, query: str, *args: object, **kwargs: object) -> object:
        if self._needle in query:
            raise RuntimeError("injected failure")
        return await self._conn.execute(query, *args, **kwargs)


async def one(conn: psycopg.AsyncConnection, query: str, *params: object) -> tuple:
    return await (await conn.execute(query, params)).fetchone()


@requires_db
class StoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._db = fresh_database()
        self.url = url = await self._db.__aenter__()
        self.conn = await psycopg.AsyncConnection.connect(url, autocommit=True)
        await store.upsert_channel(self.conn, CHANNEL, in_scope=True)

    async def asyncTearDown(self) -> None:
        await self.conn.close()
        await self._db.__aexit__(None, None, None)

    async def test_upsert_is_idempotent_and_edits_overwrite(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="backfill")
        edited = make_message(1, content="edited", edited_at=NOW)
        await store.upsert_message(self.conn, edited, gate_open=True, source="backfill")
        row = await one(self.conn, "SELECT count(*), max(content), max(source) FROM messages")
        self.assertEqual(row, (1, "edited", "live"))

    async def test_gate_closed_stores_pending_without_content(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=False, source="live")
        row = await one(self.conn, "SELECT content_state, content, raw FROM messages WHERE id = 1")
        self.assertEqual(row, ("pending", None, None))

    async def test_closed_gate_does_not_downgrade_stored_content(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(1, content="x"), gate_open=False, source="backfill")
        row = await one(self.conn, "SELECT content_state, content FROM messages WHERE id = 1")
        self.assertEqual(row, ("stored", "hello"))

    async def test_bot_and_opted_out_authors_are_withheld(self) -> None:
        await store.upsert_message(self.conn, make_message(1, author=make_author(12, "botty", bot=True)), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(2), gate_open=True, source="live")
        purged = await store.set_opt_out(self.conn, make_author(), True, at=NOW)
        await store.upsert_message(self.conn, make_message(3), gate_open=True, source="live")
        rows = await (await self.conn.execute("SELECT id, content_state, content FROM messages ORDER BY id")).fetchall()
        self.assertEqual(purged, 1)
        self.assertEqual(rows, [(1, "withheld", None), (2, "withheld", None), (3, "withheld", None)])
        await store.set_opt_out(self.conn, make_author(), False, at=NOW)
        await store.upsert_message(self.conn, make_message(2), gate_open=True, source="backfill")
        self.assertEqual(await one(self.conn, "SELECT content FROM messages WHERE id = 2"), ("hello",))

    async def test_reactions_sync_add_remove_clear(self) -> None:
        a, b = make_author(10, "a"), make_author(11, "b")
        await store.sync_reaction_users(self.conn, 1, "A", [a, b], at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 2})
        await store.sync_reaction_users(self.conn, 1, "A", [a], at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 1})
        await store.add_reaction(self.conn, 1, b, "B", reacted_at=NOW, source="live")
        self.assertEqual(await one(self.conn, "SELECT reacted_at, source FROM reactions WHERE emoji = 'B'"), (NOW, "live"))
        await store.remove_reaction(self.conn, 1, b.id, "B", at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 1})
        await store.clear_reactions(self.conn, 1, emoji=None, at=NOW)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {})
        self.assertIsNone((await one(self.conn, "SELECT reacted_at FROM reactions WHERE user_id = 10"))[0])

    async def test_deletions_purge_content(self) -> None:
        for mid in (1, 2, 3):
            await store.upsert_message(self.conn, make_message(mid), gate_open=True, source="live")
        await store.mark_deleted(self.conn, 1, at=NOW)
        marked = await store.mark_unseen_deleted(self.conn, 100, [3], before_id=3, at=NOW)
        rows = await (await self.conn.execute("SELECT id, content_state, content FROM messages ORDER BY id")).fetchall()
        self.assertEqual(marked, 1)
        self.assertEqual(rows, [(1, "deleted", None), (2, "deleted", None), (3, "stored", "hello")])

    async def test_apply_channel_scope_purges_by_config_not_availability(self) -> None:
        excluded = ChannelFacts(id=300, name="vent", kind="TextChannel", parent_id=None, category_id=900)
        thread = ChannelFacts(id=101, name="t", kind="Thread", parent_id=100, category_id=1)
        await store.upsert_channel(self.conn, excluded, in_scope=True)
        await store.upsert_channel(self.conn, thread, in_scope=True)
        await store.upsert_message(self.conn, make_message(1, channel_id=300), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(2, channel_id=101), gate_open=True, source="live")
        for mid in (1, 2):
            await store.add_reaction(self.conn, mid, make_author(), "A", reacted_at=NOW, source="live")
        for cid in (300, 101):
            await store.save_cursor(self.conn, store.Cursor(cid, newest_seen_id=5))
        purged = await store.apply_channel_scope(self.conn, make_scope())
        rows = await (await self.conn.execute("SELECT id, in_scope FROM channels ORDER BY id")).fetchall()
        self.assertEqual(purged, 1)
        self.assertEqual(rows, [(100, True), (101, True), (300, False)])
        self.assertEqual(await one(self.conn, "SELECT array_agg(id) FROM messages"), ([2],))
        self.assertEqual(await one(self.conn, "SELECT array_agg(message_id) FROM reactions"), ([2],))
        self.assertEqual(await one(self.conn, "SELECT array_agg(channel_id) FROM ingest_cursors"), ([101],))

    async def test_apply_channel_scope_is_all_or_nothing(self) -> None:
        excluded = ChannelFacts(id=300, name="vent", kind="TextChannel", parent_id=None, category_id=900)
        await store.upsert_channel(self.conn, excluded, in_scope=True)
        await store.upsert_message(self.conn, make_message(1, channel_id=300), gate_open=True, source="live")
        with self.assertRaises(RuntimeError):
            await store.apply_channel_scope(FailOn(self.conn, "DELETE FROM ingest_cursors"), make_scope())
        self.assertEqual(await one(self.conn, "SELECT in_scope FROM channels WHERE id = 300"), (True,))
        self.assertEqual(await one(self.conn, "SELECT count(*) FROM messages"), (1,))

    async def test_set_opt_out_is_all_or_nothing(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        with self.assertRaises(RuntimeError):
            await store.set_opt_out(FailOn(self.conn, "UPDATE messages"), make_author(), True, at=NOW)
        self.assertEqual(await one(self.conn, "SELECT opted_out_at FROM members WHERE id = 10"), (None,))

    async def test_replayed_create_never_resurrects_a_deleted_message(self) -> None:
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        await store.mark_deleted(self.conn, 1, at=NOW)
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="backfill")
        row = await one(self.conn, "SELECT content_state, content, raw, deleted_at FROM messages WHERE id = 1")
        self.assertEqual(row, ("deleted", None, None, NOW))

    async def test_delete_before_create_leaves_a_tombstone(self) -> None:
        await store.mark_deleted(self.conn, 1, at=NOW)
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        row = await one(self.conn, "SELECT content_state, content, raw, deleted_at FROM messages WHERE id = 1")
        self.assertEqual(row, ("deleted", None, None, NOW))

    async def test_opt_out_racing_an_insert_never_leaves_content(self) -> None:
        await store.upsert_member(self.conn, make_author())
        other = await psycopg.AsyncConnection.connect(self.url, autocommit=True)
        self.addAsyncCleanup(other.close)
        real = store.content_state_for
        tasks = []

        async def opt_out_now() -> None:
            await store.set_opt_out(other, make_author(), True, at=NOW)

        def racing(**kwargs: bool) -> str:
            # The opt-out starts after the check and before the insert.
            tasks.append(asyncio.create_task(opt_out_now()))
            return real(**kwargs)

        async def slow_execute(query: str, *args: object, **kwargs: object) -> object:
            if query.lstrip().startswith("INSERT INTO messages"):
                await asyncio.sleep(0.3)  # give the opt-out time to commit if nothing blocks it
            return await type(self.conn).execute(self.conn, query, *args, **kwargs)

        with mock.patch.object(store, "content_state_for", racing), \
                mock.patch.object(self.conn, "execute", slow_execute):
            await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        await asyncio.gather(*tasks)
        self.assertEqual(await one(self.conn, "SELECT content_state, content, raw FROM messages"), ("withheld", None, None))
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="backfill")
        self.assertEqual(await one(self.conn, "SELECT content_state, content, raw FROM messages"), ("withheld", None, None))

    async def test_stale_replay_does_not_revert_an_edit(self) -> None:
        later = NOW + timedelta(hours=1)
        await store.upsert_message(self.conn, make_message(1, content="v2", edited_at=later), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(1, content="v1"), gate_open=True, source="backfill")
        await store.upsert_message(self.conn, make_message(1, content="v1.5", edited_at=NOW), gate_open=True, source="backfill")
        self.assertEqual(await one(self.conn, "SELECT content, edited_at FROM messages"), ("v2", later))

    async def test_open_gate_fills_a_pending_row_of_the_same_version(self) -> None:
        for edited_at in (None, NOW):
            await store.upsert_message(self.conn, make_message(1, edited_at=edited_at), gate_open=False, source="live")
            await store.upsert_message(self.conn, make_message(1, edited_at=edited_at), gate_open=True, source="backfill")
            self.assertEqual(await one(self.conn, "SELECT content_state, content FROM messages"), ("stored", "hello"))

    async def test_backfill_never_revives_a_live_removal(self) -> None:
        a = make_author()
        await store.sync_reaction_users(self.conn, 1, "A", [a], at=NOW)
        await store.remove_reaction(self.conn, 1, a.id, "A", at=NOW + timedelta(seconds=1))
        # A backfill whose user list was fetched before the removal arrives after it.
        await store.sync_reaction_users(self.conn, 1, "A", [a], at=NOW + timedelta(seconds=2))
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {})
        await store.add_reaction(self.conn, 1, a, "A", reacted_at=NOW + timedelta(seconds=3), source="live")
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 1})

    async def test_backfill_keeps_live_reactions_added_after_the_fetch(self) -> None:
        fetched_at = NOW
        await store.add_reaction(self.conn, 1, make_author(11, "b"), "A", reacted_at=NOW + timedelta(seconds=1), source="live")
        await store.sync_reaction_users(self.conn, 1, "A", [make_author()], at=fetched_at)
        self.assertEqual(await store.active_reaction_counts(self.conn, 1), {"A": 2})

    async def test_mark_unseen_deleted_with_no_seen_ids_marks_the_whole_window(self) -> None:
        for mid in (1, 2, 3):
            await store.upsert_message(self.conn, make_message(mid), gate_open=True, source="live")
        self.assertEqual(await store.mark_unseen_deleted(self.conn, 100, [], before_id=3, at=NOW), 2)

    async def test_mark_channel_deleted_clears_only_that_channel(self) -> None:
        other = ChannelFacts(id=101, name="other", kind="TextChannel", parent_id=None, category_id=1)
        await store.upsert_channel(self.conn, other, in_scope=True)
        for mid in (1, 2):
            await store.upsert_message(self.conn, make_message(mid), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(3, channel_id=101), gate_open=True, source="live")
        self.assertEqual(await store.mark_channel_deleted(self.conn, 100, at=NOW), 2)
        rows = await (
            await self.conn.execute("SELECT id, content_state, content, raw FROM messages ORDER BY id")
        ).fetchall()
        self.assertEqual([r[:2] for r in rows], [(1, "deleted"), (2, "deleted"), (3, "stored")])
        self.assertEqual([(r[2], r[3]) for r in rows[:2]], [(None, None)] * 2)
        self.assertIsNotNone(rows[2][2])

    async def test_mark_channel_deleted_covers_child_threads(self) -> None:
        thread = ChannelFacts(id=150, name="t", kind="Thread", parent_id=100, category_id=1)
        other = ChannelFacts(id=101, name="other", kind="TextChannel", parent_id=None, category_id=1)
        await store.upsert_channel(self.conn, thread, in_scope=True)
        await store.upsert_channel(self.conn, other, in_scope=True)
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(2, channel_id=150), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(3, channel_id=101), gate_open=True, source="live")
        self.assertEqual(await store.mark_channel_deleted(self.conn, 100, at=NOW), 2)
        rows = await (
            await self.conn.execute("SELECT id, content_state, content FROM messages ORDER BY id")
        ).fetchall()
        self.assertEqual([r[1] for r in rows], ["deleted", "deleted", "stored"])
        self.assertEqual([r[2] for r in rows[:2]], [None, None])
        scopes = await (await self.conn.execute("SELECT id, in_scope FROM channels ORDER BY id")).fetchall()
        self.assertEqual(scopes, [(100, False), (101, True), (150, False)])

    async def test_member_left_is_not_cleared_by_later_upserts(self) -> None:
        await store.upsert_member(self.conn, make_author())
        await store.set_member_left(self.conn, 10, NOW)
        await store.upsert_message(self.conn, make_message(1), gate_open=True, source="backfill")
        self.assertEqual(await one(self.conn, "SELECT left_at FROM members WHERE id = 10"), (NOW,))

    async def test_cursor_roundtrip(self) -> None:
        cursor = await store.load_cursor(self.conn, 100)
        self.assertEqual((cursor.newest_seen_id, cursor.backfill_complete), (None, False))
        cursor.newest_seen_id, cursor.oldest_seen_id, cursor.backfill_complete = 9, 1, True
        await store.save_cursor(self.conn, cursor)
        again = await store.load_cursor(self.conn, 100)
        self.assertEqual((again.newest_seen_id, again.oldest_seen_id, again.backfill_complete), (9, 1, True))


if __name__ == "__main__":
    unittest.main()
