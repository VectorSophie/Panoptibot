import unittest

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.commands.health import format_health, load_channel_progress
from datetime import UTC, datetime


@requires_db
class ChannelProgressTest(unittest.IsolatedAsyncioTestCase):
    async def test_in_scope_channel_without_cursor_counts_as_not_done(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(
                    "INSERT INTO channels (id, name, kind, in_scope) VALUES"
                    " (1, 'done', 'TextChannel', true), (2, 'failing', 'TextChannel', true),"
                    " (3, 'out', 'TextChannel', false)"
                )
                await conn.execute(
                    "INSERT INTO ingest_cursors (channel_id, backfill_complete) VALUES (1, true)"
                )
                channels = await load_channel_progress(conn)
        self.assertEqual(channels, [("done", True, 0), ("failing", False, 0)])
        text = format_health(
            now=datetime.now(UTC), db_ms=1.0, qdrant_ok=True, beats={}, channels=channels, gate="open", errors_1h=0
        )
        self.assertIn("backfill: 1/2 channels done", text)


if __name__ == "__main__":
    unittest.main()
