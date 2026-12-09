from __future__ import annotations

from contextlib import asynccontextmanager
from time import monotonic
from typing import AsyncIterator

import psycopg


class Database:
    """One short-lived connection per operation.

    # ponytail: no pool; per-operation connects are a few ms locally and make DB outages
    # trivially survivable. Switch to psycopg_pool if event volume ever makes this hot.
    """

    def __init__(self, url: str, connect_timeout: int = 5) -> None:
        self.url = url
        self.connect_timeout = connect_timeout

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection]:
        async with await psycopg.AsyncConnection.connect(
            self.url, connect_timeout=self.connect_timeout
        ) as conn:
            yield conn

    async def ping(self) -> float | None:
        started = monotonic()
        try:
            async with self.connection() as conn:
                await conn.execute("SELECT 1")
        except (psycopg.Error, OSError):
            return None
        return (monotonic() - started) * 1000
