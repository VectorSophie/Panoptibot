from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator
from uuid import uuid4
import os
import unittest

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from panoptibot.db.migrate import apply_migrations

TEST_URL = os.getenv("TEST_DATABASE_URL", "")
requires_db = unittest.skipUnless(TEST_URL, "TEST_DATABASE_URL not set")


@asynccontextmanager
async def fresh_database() -> AsyncIterator[str]:
    name = f"pb_test_{uuid4().hex[:12]}"
    async with await psycopg.AsyncConnection.connect(TEST_URL, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = make_conninfo(TEST_URL, dbname=name)
    try:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            await apply_migrations(conn)
        yield url
    finally:
        async with await psycopg.AsyncConnection.connect(TEST_URL, autocommit=True) as admin:
            await admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )
