"""Run records and source locking for the analysis pipeline (spec 2, section 4). Used with the
panoptibot_analysis role on the GPU host. Nothing here reads or writes message text."""
from __future__ import annotations

import subprocess
from importlib.metadata import version
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


def code_version() -> str:
    """The git commit of the running checkout, or the package version when there is no git checkout."""
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return f"panoptibot {version('panoptibot')}"


async def begin_run(conn: psycopg.AsyncConnection, kind: str, *, config: dict[str, Any]) -> int:
    row = await (
        await conn.execute(
            "INSERT INTO analysis.runs (kind, code_version, config) VALUES (%s, %s, %s) RETURNING id",
            (kind, code_version(), Jsonb(config)),
        )
    ).fetchone()
    return int(row[0])


async def finish_run(
    conn: psycopg.AsyncConnection,
    run_id: int,
    *,
    ok: bool,
    counts: dict[str, Any] | None = None,
    resources: dict[str, Any] | None = None,
    error: BaseException | None = None,
) -> None:
    """`error` is recorded as its type and message: exceptions from this code carry ids and counts, never text."""
    await conn.execute(
        "UPDATE analysis.runs SET status = %s, finished_at = now(), counts = %s, resources = %s, error = %s"
        " WHERE id = %s",
        (
            "ok" if ok else "failed", Jsonb(counts or {}), Jsonb(resources or {}),
            None if error is None else f"{type(error).__name__}: {error}"[:500], run_id,
        ),
    )


async def lock_sources(conn: psycopg.AsyncConnection, ids: list[int]) -> list[int]:
    """Share-lock these messages and return the ones still visible. Call it first in every write transaction
    that references messages: it takes locks in the same order as the bot's deletions, so the two never
    deadlock, and a message deleted meanwhile is simply absent from the result."""
    row = await (await conn.execute("SELECT analysis.lock_sources(%s::bigint[])", (ids,))).fetchone()
    return list(row[0])
