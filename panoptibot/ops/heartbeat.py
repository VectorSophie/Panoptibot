from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


async def beat(conn: psycopg.AsyncConnection, service: str, details: dict[str, Any]) -> None:
    await conn.execute(
        "INSERT INTO heartbeat (service, beat_at, details) VALUES (%s, now(), %s)"
        " ON CONFLICT (service) DO UPDATE SET beat_at = now(), details = EXCLUDED.details",
        (service, Jsonb(details)),
    )


async def read_beats(conn: psycopg.AsyncConnection) -> dict[str, tuple[datetime, dict[str, Any]]]:
    rows = await (await conn.execute("SELECT service, beat_at, details FROM heartbeat")).fetchall()
    return {service: (beat_at, details) for service, beat_at, details in rows}
