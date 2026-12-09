from datetime import UTC, datetime
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import CHANNEL, make_author, make_message, make_scope
from panoptibot.ingest.facts import ChannelFacts
from panoptibot.ingest import store

NOW = datetime(2026, 12, 9, tzinfo=UTC)


async def one(conn: psycopg.AsyncConnection, query: str, *params: object) -> tuple:
    return await (await conn.execute(query, params)).fetchone()


@requires_db
class StoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._db = fresh_database()
        url = await self._db.__aenter__()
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
        purged = await store.apply_channel_scope(self.conn, make_scope())
        rows = await (await self.conn.execute("SELECT id, in_scope FROM channels ORDER BY id")).fetchall()
        self.assertEqual(purged, 1)
        self.assertEqual(rows, [(100, True), (101, True), (300, False)])
        self.assertEqual(await one(self.conn, "SELECT array_agg(id) FROM messages"), ([2],))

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
