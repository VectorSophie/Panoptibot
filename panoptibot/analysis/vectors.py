"""Qdrant side of privacy propagation (spec 2, section 5.2): the bot deletes the points that the analysis.forget
trigger queued in analysis.vector_purge."""
from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import Callable

import psycopg

from panoptibot.db.database import Database

COLLECTION = "pb_messages"
PURGE_BATCH = 500


def delete_points(url: str, api_key: str, ids: list[int]) -> None:
    """Delete message points; raises on failure. A collection that does not exist yet holds nothing to delete."""
    request = urllib.request.Request(
        f"{url}/collections/{COLLECTION}/points/delete?wait=true",
        data=json.dumps({"points": ids}).encode(),
        headers={"api-key": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30):
            pass
    except urllib.error.HTTPError as exc:
        if not (exc.code == 404 and b"doesn't exist" in exc.read()):
            raise


async def drain_vector_purge(db: Database, delete: Callable[[list[int]], None]) -> int:
    """Delete queued points in batches, removing each batch from the queue only after Qdrant confirmed it."""
    total = 0
    while True:
        async with db.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT point_id FROM analysis.vector_purge ORDER BY point_id LIMIT %s", (PURGE_BATCH,)
                )
            ).fetchall()
            ids = [row[0] for row in rows]
            if not ids:
                return total
            await asyncio.to_thread(delete, ids)
            await conn.execute("DELETE FROM analysis.vector_purge WHERE point_id = ANY(%s)", (ids,))
        total += len(ids)


async def purge_queue_length(conn: psycopg.AsyncConnection) -> int:
    row = await (await conn.execute("SELECT count(*) FROM analysis.vector_purge")).fetchone()
    return int(row[0])
