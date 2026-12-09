import unittest

import psycopg
from psycopg.conninfo import make_conninfo

from dbtest import TEST_URL, fresh_database, requires_db
from contextlib import asynccontextmanager
from uuid import uuid4

from psycopg import sql

from panoptibot.db.roles import ensure_ml_role

SEED = """
INSERT INTO channels (id, name, kind, in_scope) VALUES (1, 'general', 'TextChannel', true),
                                                     (2, 'vent', 'TextChannel', false);
INSERT INTO members (id, display_name, is_bot, opted_out_at) VALUES
    (10, 'alice', false, NULL), (11, 'bob', false, now()), (12, 'botty', true, NULL);
INSERT INTO messages (id, channel_id, author_id, created_at, content, content_state, source, deleted_at) VALUES
    (100, 1, 10, now(), '1', 'stored', 'live', NULL),
    (101, 2, 10, now(), 'other channel', 'stored', 'live', NULL),
    (102, 1, 11, now(), NULL, 'withheld', 'live', NULL),
    (103, 1, 10, now(), NULL, 'deleted', 'live', now()),
    (104, 1, 10, now(), NULL, 'pending', 'live', NULL),
    (105, 1, 12, now(), NULL, 'withheld', 'live', NULL),
    (106, 1, 11, now(), 'secret optout', 'stored', 'live', NULL),
    (107, 1, 12, now(), 'secret bot', 'stored', 'live', NULL),
    (108, 1, 10, now(), 'secret deleted', 'stored', 'live', now());
INSERT INTO reactions (message_id, user_id, emoji, source, removed_at) VALUES
    (100, 10, 'A', 'live', NULL), (100, 11, 'A', 'live', NULL),
    (100, 10, 'B', 'live', now()), (101, 10, 'A', 'live', NULL);
"""

RAW_TABLES = (
    "messages", "members", "reactions", "channels", "ingest_cursors", "scope_state", "schema_migrations",
)


@asynccontextmanager
async def test_role():
    """A per-run ML role name. Tests never touch the real `panoptibot_ml`, which is cluster-wide."""
    name = f"pb_test_ml_{uuid4().hex[:12]}"
    try:
        yield name
    finally:
        async with await psycopg.AsyncConnection.connect(TEST_URL, autocommit=True) as admin:
            await admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))


@requires_db
class ViewsTest(unittest.IsolatedAsyncioTestCase):
    async def test_views_filter_scope_optout_deleted_pending_and_bots(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(SEED)
                messages = await (await conn.execute("SELECT id FROM v_messages ORDER BY id")).fetchall()
                reactions = await (
                    await conn.execute("SELECT message_id, user_id, emoji FROM v_reactions")
                ).fetchall()
                members = await (await conn.execute("SELECT id FROM v_members ORDER BY id")).fetchall()
        self.assertEqual(messages, [(100,)])
        self.assertEqual(reactions, [(100, 10, "A")])
        self.assertEqual(members, [(10,)])

    async def test_ml_role_reads_only_filtered_rows_and_no_tables(self) -> None:
        async with test_role() as role, fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(SEED)
                await ensure_ml_role(conn, "test-ml-password", role=role)
                await ensure_ml_role(conn, "test-ml-password", role=role)  # idempotent
            ml_url = make_conninfo(url, user=role, password="test-ml-password")
            async with await psycopg.AsyncConnection.connect(ml_url, autocommit=True) as ml:
                await ml.execute("SELECT * FROM heartbeat")
                messages = await (await ml.execute("SELECT id, content FROM v_messages")).fetchall()
                reactions = await (
                    await ml.execute("SELECT message_id, user_id, emoji FROM v_reactions")
                ).fetchall()
                members = await (await ml.execute("SELECT id FROM v_members")).fetchall()
                for table in RAW_TABLES:
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=table):
                        await ml.execute(f"SELECT * FROM {table}")
        self.assertEqual(messages, [(100, "1")])
        self.assertEqual(reactions, [(100, 10, "A")])
        self.assertEqual(members, [(10,)])

    async def test_caller_predicates_never_see_filtered_rows(self) -> None:
        # Without security_barrier the planner may push this cast below the view's filters
        # and the error would echo an excluded row's content.
        async with test_role() as role, fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(SEED)
                await ensure_ml_role(conn, "test-ml-password", role=role)
            ml_url = make_conninfo(url, user=role, password="test-ml-password")
            async with await psycopg.AsyncConnection.connect(ml_url, autocommit=True) as ml:
                rows = await (
                    await ml.execute("SELECT id FROM v_messages WHERE content::int = 1")
                ).fetchall()
        self.assertEqual(rows, [(100,)])


if __name__ == "__main__":
    unittest.main()
