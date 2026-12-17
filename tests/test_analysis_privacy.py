"""Spec 2, section 5: derived analysis data follows the deletion and opt-out rules of its source messages.
All data here is synthetic."""
import asyncio
import unittest
from datetime import UTC, datetime

import psycopg

from dbtest import fresh_database, requires_db
from factories import CHANNEL, make_author, make_message, make_scope
from panoptibot.ingest import store
from panoptibot.ingest.facts import ChannelFacts

NOW = datetime(2026, 12, 17, tzinfo=UTC)
ALICE, BOB = make_author(10, "alice"), make_author(11, "bob")
OTHER = ChannelFacts(id=200, name="other", kind="TextChannel", parent_id=None, category_id=1)

# Columns of analysis tables that can carry text or ids derived from message content, each handled by
# analysis.forget. Every other text or jsonb column must be listed as metadata. A new derived column fails
# test_every_content_column_is_handled until forget covers it and it is added here.
CONTENT = {
    ("assignments", "message_id"), ("assignments", "reason"),
    ("subtopic_members", "message_id"),
    ("conversations", "title"), ("conversations", "description"), ("conversations", "text_source_ids"),
    ("subtopics", "title"), ("subtopics", "text_source_ids"),
    ("audits", "reason"),
    ("vector_purge", "point_id"),
}
METADATA = {
    ("runs", "kind"), ("runs", "status"), ("runs", "code_version"), ("runs", "config"), ("runs", "counts"),
    ("runs", "resources"), ("runs", "error"),
    ("conversations", "status"),
    ("assignments", "decision"), ("assignments", "evidence"), ("assignments", "flags"),
    ("lineage", "kind"),
    ("relations", "kind"), ("relations", "evidence"), ("relations", "origin"),
    ("audits", "model"), ("audits", "verdict"), ("audits", "split_points"), ("audits", "kind"),
    ("corrections", "op"), ("corrections", "args"), ("corrections", "status"), ("corrections", "origin"),
}


async def rows(conn: psycopg.AsyncConnection, query: str, *params: object) -> list[tuple]:
    return await (await conn.execute(query, params)).fetchall()


@requires_db
class AnalysisPrivacyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._db = fresh_database()
        self.url = await self._db.__aenter__()
        self.conn = await psycopg.AsyncConnection.connect(self.url, autocommit=True)
        await store.upsert_channel(self.conn, CHANNEL, in_scope=True)
        await store.upsert_channel(self.conn, OTHER, in_scope=True)
        for mid, author in ((1, ALICE), (2, BOB), (3, ALICE)):
            await store.upsert_message(self.conn, make_message(mid, author=author), gate_open=True, source="live")
        await store.upsert_message(self.conn, make_message(4, channel_id=200, author=BOB), gate_open=True, source="live")
        # one conversation of messages 1 to 3 with a title, a subtopic, reasons and an audit; one of message 4
        self.run_id = (await rows(self.conn, "INSERT INTO analysis.runs (kind, code_version) VALUES ('nightly', 't')"
                                  " RETURNING id"))[0][0]
        self.conv, self.conv2 = [r[0] for r in await rows(
            self.conn,
            "INSERT INTO analysis.conversations (container_id, title, description, text_source_ids)"
            " VALUES (100, 'title', 'description', '{1,2,3}'), (200, 'title', NULL, '{4}') RETURNING id")]
        await self.conn.execute(
            "INSERT INTO analysis.assignments (message_id, conversation_id, decision, reason) VALUES"
            " (1, %(c)s, 'new', 'r1'), (2, %(c)s, 'join', 'r2'), (3, %(c)s, 'join', 'r3'), (4, %(d)s, 'new', 'r4')",
            {"c": self.conv, "d": self.conv2})
        sub = (await rows(self.conn, "INSERT INTO analysis.subtopics (conversation_id, level, title, text_source_ids)"
                                     " VALUES (%s, 0, 'sub', '{1,2}') RETURNING id", self.conv))[0][0]
        await self.conn.execute("INSERT INTO analysis.subtopic_members VALUES (%s, 1), (%s, 2)", (sub, sub))
        await self.conn.execute("INSERT INTO analysis.audits (conversation_id, run_id, model, verdict, reason)"
                                " VALUES (%s, %s, 'm', 'coherent', 'why')", (self.conv, self.run_id))

    async def asyncTearDown(self) -> None:
        await self.conn.close()
        await self._db.__aexit__(None, None, None)

    async def assert_conversation_text_cleared(self) -> None:
        self.assertEqual(await rows(self.conn, "SELECT title, description, text_stale FROM analysis.conversations"
                                               " WHERE id = %s", self.conv), [(None, None, True)])
        self.assertEqual(await rows(self.conn, "SELECT title, text_stale FROM analysis.subtopics"), [(None, True)])
        self.assertEqual(await rows(self.conn, "SELECT reason FROM analysis.audits"), [(None,)])
        self.assertEqual(await rows(self.conn, "SELECT reason FROM analysis.assignments WHERE conversation_id = %s"
                                               " AND reason IS NOT NULL", self.conv), [])

    async def assert_other_conversation_untouched(self) -> None:
        self.assertEqual(await rows(self.conn, "SELECT title, text_stale FROM analysis.conversations WHERE id = %s",
                                    self.conv2), [("title", False)])
        self.assertEqual(await rows(self.conn, "SELECT reason, stale FROM analysis.assignments WHERE message_id = 4"),
                         [("r4", False)])

    async def queued(self) -> list[int]:
        return [r[0] for r in await rows(self.conn, "SELECT point_id FROM analysis.vector_purge ORDER BY 1")]

    async def test_deleted_message_is_forgotten(self) -> None:
        await store.mark_deleted(self.conn, 2, at=NOW)
        self.assertEqual(await rows(self.conn, "SELECT message_id, stale FROM analysis.assignments"
                                               " WHERE conversation_id = %s ORDER BY 1", self.conv),
                         [(1, False), (3, False)])
        self.assertEqual(await rows(self.conn, "SELECT message_id FROM analysis.subtopic_members"), [(1,)])
        await self.assert_conversation_text_cleared()
        await self.assert_other_conversation_untouched()
        self.assertEqual(await self.queued(), [2])

    async def test_opt_out_forgets_every_message_by_the_author(self) -> None:
        await store.set_opt_out(self.conn, ALICE, True, at=NOW)
        self.assertEqual(await rows(self.conn, "SELECT message_id FROM analysis.assignments ORDER BY 1"), [(2,), (4,)])
        await self.assert_conversation_text_cleared()
        await self.assert_other_conversation_untouched()
        self.assertEqual(await self.queued(), [1, 3])

    async def test_channel_leaving_scope_forgets_its_messages(self) -> None:
        await store.apply_channel_scope(self.conn, make_scope(include=frozenset({100})))  # 200 leaves
        self.assertEqual(await rows(self.conn, "SELECT message_id FROM analysis.assignments ORDER BY 1"),
                         [(1,), (2,), (3,)])
        self.assertEqual(await rows(self.conn, "SELECT title, text_stale FROM analysis.conversations WHERE id = %s",
                                    self.conv2), [(None, True)])
        self.assertEqual(await self.queued(), [4])

    async def test_channel_deletion_forgets_its_messages(self) -> None:
        await store.mark_channel_deleted(self.conn, 200, at=NOW)
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.assignments WHERE message_id = 4"), [(0,)])
        self.assertEqual(await self.queued(), [4])

    async def test_edit_keeps_membership_but_invalidates_derived_data(self) -> None:
        edited = make_message(2, author=BOB, content="changed", edited_at=NOW)
        await store.upsert_message(self.conn, edited, gate_open=True, source="live")
        self.assertEqual(await rows(self.conn, "SELECT message_id, stale FROM analysis.assignments"
                                               " WHERE conversation_id = %s ORDER BY 1", self.conv),
                         [(1, False), (2, True), (3, False)])
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.subtopic_members"), [(2,)])
        await self.assert_conversation_text_cleared()
        await self.assert_other_conversation_untouched()
        self.assertEqual(await self.queued(), [2])

    async def test_unchanged_replay_touches_nothing(self) -> None:
        await store.upsert_message(self.conn, make_message(2, author=BOB), gate_open=True, source="backfill",
                                   verified_at=NOW)
        await store.upsert_message(self.conn, make_message(1, author=ALICE), gate_open=False, source="live")
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.assignments WHERE reason IS NOT NULL"),
                         [(4,)])
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.conversations WHERE title IS NOT NULL"),
                         [(2,)])
        self.assertEqual(await self.queued(), [])

    async def test_insert_guard_skips_rows_for_invisible_messages(self) -> None:
        await store.mark_deleted(self.conn, 2, at=NOW)
        await store.set_opt_out(self.conn, ALICE, True, at=NOW)
        await self.conn.execute("DELETE FROM analysis.assignments")
        await self.conn.execute(
            "INSERT INTO analysis.assignments (message_id, conversation_id, decision) VALUES"
            " (1, %(c)s, 'new'), (2, %(c)s, 'join'), (4, %(d)s, 'new'), (999, %(c)s, 'join')",
            {"c": self.conv, "d": self.conv2})
        self.assertEqual(await rows(self.conn, "SELECT message_id FROM analysis.assignments"), [(4,)])

    async def test_text_guard_drops_text_drawn_from_an_invisible_message(self) -> None:
        await store.mark_deleted(self.conn, 2, at=NOW)
        await self.conn.execute("UPDATE analysis.conversations SET title = 'new', text_source_ids = '{1,2}',"
                                " text_stale = false WHERE id = %s", (self.conv,))
        await self.conn.execute("UPDATE analysis.conversations SET title = 'kept', text_source_ids = '{4}'"
                                " WHERE id = %s", (self.conv2,))
        got = await rows(self.conn, "INSERT INTO analysis.subtopics (conversation_id, level, title, text_source_ids)"
                                    " VALUES (%s, 1, 'sub', '{2,3}') RETURNING title, text_stale", self.conv)
        self.assertEqual(got, [(None, True)])
        self.assertEqual(await rows(self.conn, "SELECT id, title, text_stale FROM analysis.conversations ORDER BY id"),
                         [(self.conv, None, True), (self.conv2, "kept", False)])

    async def test_deletion_during_a_write_waits_and_then_forgets_it(self) -> None:
        await self.conn.execute("DELETE FROM analysis.assignments WHERE message_id = 3")
        async with await psycopg.AsyncConnection.connect(self.url) as writer:
            await writer.execute("INSERT INTO analysis.assignments (message_id, conversation_id, decision)"
                                 " VALUES (3, %s, 'join')", (self.conv,))
            deleter = asyncio.create_task(store.mark_deleted(self.conn, 3, at=NOW))
            await asyncio.sleep(0.5)
            self.assertFalse(deleter.done(), "the deletion must wait for the writer's share lock")
            await writer.commit()
            await asyncio.wait_for(deleter, 5)
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.assignments WHERE message_id = 3"), [(0,)])

    async def test_write_during_a_deletion_waits_and_then_skips(self) -> None:
        await self.conn.execute("DELETE FROM analysis.assignments WHERE message_id = 3")
        async with await psycopg.AsyncConnection.connect(self.url) as deleter:
            await store.mark_deleted(deleter, 3, at=NOW)  # uncommitted: the row lock is held
            write = asyncio.create_task(self.conn.execute(
                "INSERT INTO analysis.assignments (message_id, conversation_id, decision) VALUES (3, %s, 'join')",
                (self.conv,)))
            await asyncio.sleep(0.5)
            self.assertFalse(write.done(), "the write must wait for the deletion")
            await deleter.commit()
            await asyncio.wait_for(write, 5)
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.assignments WHERE message_id = 3"), [(0,)])

    async def test_text_write_and_deletion_do_not_deadlock(self) -> None:
        # The writer locks its sources first (lock_sources), the order the bot's update also takes.
        async with await psycopg.AsyncConnection.connect(self.url) as writer:
            self.assertEqual(await (await writer.execute("SELECT analysis.lock_sources('{1,2,3}')")).fetchone(),
                             ([1, 2, 3],))
            deleter = asyncio.create_task(store.mark_deleted(self.conn, 2, at=NOW))
            await asyncio.sleep(0.3)
            await writer.execute("UPDATE analysis.conversations SET title = 'fresh', text_source_ids = '{1,2,3}',"
                                 " text_stale = false WHERE id = %s", (self.conv,))
            await writer.commit()
            await asyncio.wait_for(deleter, 5)
        await self.assert_conversation_text_cleared()

    async def test_finished_run_beats_the_analysis_heartbeat(self) -> None:
        await self.conn.execute("UPDATE analysis.runs SET status = 'failed' WHERE id = %s", (self.run_id,))
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM heartbeat WHERE service = 'analysis'"), [(0,)])
        run = (await rows(self.conn, "INSERT INTO analysis.runs (kind, code_version, counts)"
                                     " VALUES ('nightly', 't', '{\"messages\": 0}') RETURNING id"))[0][0]
        await self.conn.execute("UPDATE analysis.runs SET status = 'ok', finished_at = now() WHERE id = %s", (run,))
        details = await rows(self.conn, "SELECT details FROM heartbeat WHERE service = 'analysis'")
        self.assertEqual(details, [({"run_id": run, "kind": "nightly", "counts": {"messages": 0}},)])

    async def test_reply_links_follow_observations(self) -> None:
        await self.conn.execute("UPDATE messages SET reply_to_id = 4 WHERE id = 3")
        self.assertEqual(await rows(self.conn, "SELECT message_id, parent_id, conversation_id, parent_conversation_id"
                                               " FROM analysis.reply_links"), [(3, 4, self.conv, self.conv2)])
        await store.mark_deleted(self.conn, 4, at=NOW)
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.reply_links"), [(0,)])

    async def test_every_content_column_is_handled(self) -> None:
        columns = set(await rows(
            self.conn,
            "SELECT c.table_name, c.column_name FROM information_schema.columns c"
            " JOIN information_schema.tables t USING (table_schema, table_name)"
            " WHERE c.table_schema = 'analysis' AND t.table_type = 'BASE TABLE'"
            " AND (c.data_type IN ('text', 'jsonb', 'ARRAY') OR c.column_name LIKE '%%message_id%%'"
            "      OR c.column_name = 'point_id')"))
        self.assertEqual(columns - CONTENT - METADATA, set(), "classify new columns and handle content in forget")
        self.assertEqual(CONTENT - columns, set())


if __name__ == "__main__":
    unittest.main()
