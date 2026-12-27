"""Spec 2, section 4.2: the GPU-host analysis role reads only the filtered views and writes only analysis tables."""
import unittest
from contextlib import asynccontextmanager
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from dbtest import TEST_URL, fresh_database, requires_db
from panoptibot.db.roles import ensure_analysis_role
from test_db_views import RAW_TABLES, SEED

PASSWORD = "test-analysis-password"


@asynccontextmanager
async def analysis_role():
    """A per-run role name; roles are cluster-wide, so tests never touch the real one. Enter it before
    fresh_database(), so the database (and the role's grants in it) is dropped first."""
    name = f"pb_test_an_{uuid4().hex[:12]}"
    try:
        yield name
    finally:
        async with await psycopg.AsyncConnection.connect(TEST_URL, autocommit=True) as admin:
            await admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))


@requires_db
class AnalysisRoleTest(unittest.IsolatedAsyncioTestCase):
    async def test_privileges(self) -> None:
        async with analysis_role() as role, fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(SEED)
                await ensure_analysis_role(conn, PASSWORD, role=role)
                await ensure_analysis_role(conn, PASSWORD, role=role)  # idempotent
            async with await psycopg.AsyncConnection.connect(
                make_conninfo(url, user=role, password=PASSWORD), autocommit=True
            ) as an:
                self.assertEqual(await (await an.execute("SELECT id FROM v_messages")).fetchall(), [(100,)])
                await an.execute("SELECT * FROM v_reactions, v_members")
                self.assertEqual(await (await an.execute("SELECT id, name FROM v_channels")).fetchall(),
                                 [(1, "general")])   # the out-of-scope channel is not visible
                for table in (*RAW_TABLES, "heartbeat", "analysis.vector_purge"):
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=table):
                        await an.execute(f"SELECT * FROM {table}")

                run = (await (await an.execute(
                    "INSERT INTO analysis.runs (kind, code_version) VALUES ('nightly', 't') RETURNING id"
                )).fetchone())[0]
                conv = (await (await an.execute(
                    "INSERT INTO analysis.conversations (container_id, run_id) VALUES (1, %s) RETURNING id", (run,)
                )).fetchone())[0]
                await an.execute("INSERT INTO analysis.assignments (message_id, conversation_id, decision)"
                                 " VALUES (100, %s, 'new')", (conv,))
                self.assertEqual(await (await an.execute("SELECT analysis.lock_sources('{100,101}')")).fetchone(),
                                 ([100],))
                self.assertEqual(await (await an.execute("SELECT conversation_id FROM analysis.reply_links"
                                                         " UNION ALL SELECT starter_id FROM analysis.thread_starts"
                                                         )).fetchall(), [])
                await an.execute("UPDATE analysis.runs SET status = 'ok' WHERE id = %s", (run,))  # beats via trigger

                await an.execute("INSERT INTO analysis.corrections (op, args) VALUES ('split', '{}')")
                self.assertEqual(await (await an.execute("SELECT status, origin FROM analysis.corrections")
                                        ).fetchall(), [("proposed", "audit")])
                for statement in (
                    "INSERT INTO analysis.corrections (op, args, status) VALUES ('split', '{}', 'accepted')",
                    "INSERT INTO analysis.corrections (op, args, origin) VALUES ('split', '{}', 'admin')",
                    "UPDATE analysis.corrections SET status = 'accepted'",
                    "DELETE FROM analysis.corrections",
                    "TRUNCATE analysis.assignments",
                    "DROP TABLE analysis.relations",
                    "ALTER TABLE analysis.runs ADD COLUMN x int",
                    "CREATE TABLE analysis.x (id int)",
                    "CREATE TABLE public.x (id int)",
                    "SELECT analysis.forget('{100}', false)",
                    "UPDATE messages SET content = NULL",
                    "INSERT INTO heartbeat (service, beat_at) VALUES ('bot', now())",
                ):
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=statement):
                        await an.execute(statement)
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                beat = await (await conn.execute("SELECT details->>'run_id' FROM heartbeat"
                                                 " WHERE service = 'analysis'")).fetchone()
        self.assertEqual(beat, (str(run),))


if __name__ == "__main__":
    unittest.main()
