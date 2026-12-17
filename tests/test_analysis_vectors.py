import unittest
import unittest.mock

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.analysis import vectors
from panoptibot.analysis.vectors import drain_vector_purge, purge_queue_length
from panoptibot.db.database import Database


@requires_db
class DrainTest(unittest.IsolatedAsyncioTestCase):
    async def test_drains_in_batches_and_keeps_points_qdrant_did_not_confirm(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute("INSERT INTO analysis.vector_purge (point_id) SELECT generate_series(1, 5)")
            db = Database(url)

            def broken(ids: list[int]) -> None:
                raise OSError("qdrant down")

            with self.assertRaises(OSError):
                await drain_vector_purge(db, broken)
            async with db.connection() as conn:
                self.assertEqual(await purge_queue_length(conn), 5)

            deleted: list[list[int]] = []
            with unittest.mock.patch.object(vectors, "PURGE_BATCH", 2):
                self.assertEqual(await drain_vector_purge(db, deleted.append), 5)
            self.assertEqual(deleted, [[1, 2], [3, 4], [5]])
            async with db.connection() as conn:
                self.assertEqual(await purge_queue_length(conn), 0)


if __name__ == "__main__":
    unittest.main()
