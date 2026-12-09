import unittest

import psycopg
from psycopg.conninfo import make_conninfo

from dbtest import fresh_database, requires_db
from panoptibot.db.roles import ML_ROLE, ensure_ml_role

SEED = """
INSERT INTO channels (id, name, kind, in_scope) VALUES (1, 'general', 'TextChannel', true),
                                                     (2, 'vent', 'TextChannel', false);
INSERT INTO members (id, display_name, is_bot, opted_out_at) VALUES
    (10, 'alice', false, NULL), (11, 'bob', false, now()), (12, 'botty', true, NULL);
INSERT INTO messages (id, channel_id, author_id, created_at, content, content_state, source, deleted_at) VALUES
    (100, 1, 10, now(), 'visible', 'stored', 'live', NULL),
    (101, 2, 10, now(), 'other channel', 'stored', 'live', NULL),
    (102, 1, 11, now(), NULL, 'withheld', 'live', NULL),
    (103, 1, 10, now(), NULL, 'deleted', 'live', now()),
    (104, 1, 10, now(), NULL, 'pending', 'live', NULL),
    (105, 1, 12, now(), NULL, 'withheld', 'live', NULL);
INSERT INTO reactions (message_id, user_id, emoji, source, removed_at) VALUES
    (100, 10, 'A', 'live', NULL), (100, 11, 'A', 'live', NULL),
    (100, 10, 'B', 'live', now()), (101, 10, 'A', 'live', NULL);
"""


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

    async def test_ml_role_reads_views_and_heartbeat_but_not_tables(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await ensure_ml_role(conn, "test-ml-password")
                await ensure_ml_role(conn, "test-ml-password")  # idempotent
            ml_url = make_conninfo(url, user=ML_ROLE, password="test-ml-password")
            async with await psycopg.AsyncConnection.connect(ml_url, autocommit=True) as ml:
                await ml.execute("SELECT * FROM v_messages")
                await ml.execute("SELECT * FROM heartbeat")
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    await ml.execute("SELECT * FROM messages")


if __name__ == "__main__":
    unittest.main()
