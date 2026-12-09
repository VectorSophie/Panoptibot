from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.bot.logger import JsonlLogger
from panoptibot.ops.heartbeat import beat, read_beats


class ErrorCounterTest(unittest.TestCase):
    def test_counts_errors(self) -> None:
        with TemporaryDirectory() as logs:
            logger = JsonlLogger("test", Path(logs))
            logger.error("a", {})
            logger.error("b", {})
            self.assertEqual(logger.errors_last_hour(), 2)


@requires_db
class HeartbeatTest(unittest.IsolatedAsyncioTestCase):
    async def test_beat_upserts(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await beat(conn, "bot", {"errors_1h": 1})
                await beat(conn, "bot", {"errors_1h": 2})
                beats = await read_beats(conn)
        self.assertEqual(list(beats), ["bot"])
        self.assertEqual(beats["bot"][1], {"errors_1h": 2})


if __name__ == "__main__":
    unittest.main()
