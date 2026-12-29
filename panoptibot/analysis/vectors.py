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


def qdrant(url: str, api_key: str, method: str, path: str, body: dict | None = None, timeout: float = 120) -> dict:
    request = urllib.request.Request(
        f"{url}/collections/{COLLECTION}{path}", data=None if body is None else json.dumps(body).encode(),
        headers={"api-key": api_key, "Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def ensure_collection(url: str, api_key: str, dim: int) -> None:
    """Create pb_messages (cosine) when missing, with payload indexes for container and conversation filters."""
    try:
        qdrant(url, api_key, "GET", "")
        return
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    qdrant(url, api_key, "PUT", "", {"vectors": {"size": dim, "distance": "Cosine"}})
    for field in ("container", "conversation"):
        qdrant(url, api_key, "PUT", "/index?wait=true", {"field_name": field, "field_schema": "integer"})


def upsert_points(url: str, api_key: str, points: list[dict]) -> None:
    """points: {"id": message id, "vector": [...], "payload": {"container", "conversation", "t"}}; ids only."""
    qdrant(url, api_key, "PUT", "/points?wait=true", {"points": points})


def point_ids(url: str, api_key: str, container: int | None = None) -> set[int]:
    out: set[int] = set()
    body: dict = {"limit": 10000, "with_payload": False, "with_vector": False}
    if container is not None:
        body["filter"] = {"must": [{"key": "container", "match": {"value": container}}]}
    try:
        while True:
            result = qdrant(url, api_key, "POST", "/points/scroll", body)["result"]
            out.update(int(p["id"]) for p in result["points"])
            if result.get("next_page_offset") is None:
                return out
            body["offset"] = result["next_page_offset"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return out
        raise


def vectors_of(url: str, api_key: str, ids: list[int]) -> dict[int, list[float]]:
    out: dict[int, list[float]] = {}
    for k in range(0, len(ids), 1000):
        result = qdrant(url, api_key, "POST", "/points", {"ids": ids[k:k + 1000], "with_vector": True,
                                                         "with_payload": False})["result"]
        out.update({int(p["id"]): p["vector"] for p in result})
    return out


def set_conversation(url: str, api_key: str, conversation: int, ids: list[int]) -> None:
    qdrant(url, api_key, "POST", "/points/payload?wait=true", {"payload": {"conversation": conversation}, "points": ids})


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
