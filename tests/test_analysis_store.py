import unittest
from argparse import Namespace
from unittest import mock

import psycopg
from psycopg.conninfo import make_conninfo

from dbtest import fresh_database, requires_db
from panoptibot.analysis.store import begin_run, code_version, finish_run, lock_sources
from panoptibot.db.roles import ensure_analysis_role
from scripts import analysis as cli
from test_analysis_role import PASSWORD, analysis_role
from test_db_views import SEED


async def one(conn: psycopg.AsyncConnection, query: str, *params: object) -> tuple:
    return await (await conn.execute(query, params)).fetchone()


class CodeVersionTest(unittest.TestCase):
    def test_git_commit_or_package_version(self) -> None:
        self.assertRegex(code_version(), r"^([0-9a-f]{40}|panoptibot \S+)$")


@requires_db
class RunsTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_run_records_the_error_and_does_not_beat(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                run = await begin_run(conn, "backfill", config={"budget_hours": 1})
                await finish_run(conn, run, ok=False, error=TimeoutError("container 5 after 40 messages"))
                self.assertEqual(
                    await one(conn, "SELECT kind, status, error, config FROM analysis.runs WHERE id = %s", run),
                    ("backfill", "failed", "TimeoutError: container 5 after 40 messages", {"budget_hours": 1}))
                self.assertIsNone(await one(conn, "SELECT 1 FROM heartbeat WHERE service = 'analysis'"))

    async def test_nightly_with_the_analysis_role_records_an_empty_run_and_beats(self) -> None:
        async with analysis_role() as role, fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(SEED)
                await ensure_analysis_role(conn, PASSWORD, role=role)
            an_url = make_conninfo(url, user=role, password=PASSWORD)
            run, _ = await cli.run(an_url, "nightly", cli.nightly_work, Namespace(budget=1.0, backfill="none", phase_a_days=30.0))
            async with await psycopg.AsyncConnection.connect(an_url, autocommit=True) as an:
                self.assertEqual(await lock_sources(an, [101, 100, 999]), [100])
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                self.assertEqual(await one(conn, "SELECT status, counts FROM analysis.runs WHERE id = %s", run),
                                 ("ok", {"containers": 0, "containers_autostarted": 0, "containers_pending": 0,
                                         "reasons_expired": 0, "empty_conversations_removed": 0}))
                self.assertEqual(await one(conn, "SELECT details->>'run_id' FROM heartbeat"
                                                 " WHERE service = 'analysis'"), (str(run),))

    async def test_containers_run_largest_backlog_first_then_smallest(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute("""
                    INSERT INTO channels (id, name, kind, in_scope) VALUES (1, 'a', 'TextChannel', true),
                        (3, 'b', 'TextChannel', true), (4, 'c', 'TextChannel', true);
                    INSERT INTO members (id, display_name, is_bot) VALUES (10, 'alice', false);
                    INSERT INTO messages (id, channel_id, author_id, created_at, content, content_state, source)
                        SELECT i, c, 10, now(), 'x', 'stored', 'live'
                        FROM (VALUES (100, 1), (101, 3), (102, 3), (103, 3), (104, 4), (105, 4)) v (i, c);
                    INSERT INTO analysis.containers (container_id, assigned_through)
                        VALUES (1, 0), (3, 0), (4, 0), (5, 0);""")
                self.assertEqual(await cli._started(conn), [3, 5, 1, 4])

    async def test_check_passes_for_the_analysis_role_and_fails_for_the_owner(self) -> None:
        async with analysis_role() as role, fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await ensure_analysis_role(conn, PASSWORD, role=role)
            with mock.patch.object(cli.urllib.request, "urlopen", side_effect=OSError("down")):
                as_role = dict(await cli.check(make_conninfo(url, user=role, password=PASSWORD), "http://q", "k"))
                as_owner = dict(await cli.check(url, "http://q", "k"))
        self.assertEqual(as_role, {"reads v_messages": True, "reads analysis": True,
                                   "cannot read raw messages": True, "qdrant ready": False,
                                   "llm endpoint serves the model": False})
        self.assertFalse(as_owner["cannot read raw messages"])


if __name__ == "__main__":
    unittest.main()
