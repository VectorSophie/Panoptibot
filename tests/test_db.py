import unittest

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.db.database import Database
from panoptibot.db.migrate import apply_migrations


class DatabasePingTest(unittest.IsolatedAsyncioTestCase):
    async def test_ping_returns_none_when_unreachable(self) -> None:
        db = Database("postgresql://nobody:x@127.0.0.1:1/none", connect_timeout=1)
        self.assertIsNone(await db.ping())


@requires_db
class MigrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_migrations_are_idempotent_and_ping_works(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                self.assertEqual(await apply_migrations(conn), [])
            self.assertIsNotNone(await Database(url).ping())

    async def test_content_only_allowed_when_stored(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                with self.assertRaises(psycopg.errors.CheckViolation):
                    await conn.execute(
                        "INSERT INTO messages (id, channel_id, author_id, created_at, content,"
                        " content_state, source) VALUES (1, 1, 1, now(), 'hi', 'pending', 'live')"
                    )
                await conn.execute(
                    "INSERT INTO messages (id, channel_id, author_id, created_at, content,"
                    " content_state, source) VALUES (2, 1, 1, now(), 'hi', 'stored', 'live')"
                )

    async def test_connection_rolls_back_on_error(self) -> None:
        async with fresh_database() as url:
            db = Database(url)
            with self.assertRaises(RuntimeError):
                async with db.connection() as conn:
                    await conn.execute("INSERT INTO heartbeat (service, beat_at) VALUES ('x', now())")
                    raise RuntimeError("boom")
            async with db.connection() as conn:
                row = await (await conn.execute("SELECT count(*) FROM heartbeat")).fetchone()
            self.assertEqual(row[0], 0)


if __name__ == "__main__":
    unittest.main()
