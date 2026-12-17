from __future__ import annotations

import asyncio
import traceback
import urllib.request
from datetime import UTC, datetime
from typing import Any

import discord
import psycopg
from discord import app_commands

from panoptibot.analysis.vectors import purge_queue_length
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.security import enforce_command_access
from panoptibot.ops.heartbeat import read_beats
from panoptibot.scope.gate import load_gate, next_gate_action


def _age(now: datetime, then: datetime) -> str:
    seconds = int((now - then).total_seconds())
    if seconds < 120:
        return f"{seconds}s ago"
    if seconds < 7200:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


def format_health(
    *,
    now: datetime,
    db_ms: float | None,
    qdrant_ok: bool,
    beats: dict[str, tuple[datetime, dict[str, Any]]],
    channels: list[tuple[str, bool, int]],
    gate: str,
    errors_1h: int,
    purge_pending: int | None = None,
) -> str:
    lines = [
        f"postgres: ok ({db_ms:.1f} ms)" if db_ms is not None else "postgres: DOWN",
        f"qdrant: {'ok' if qdrant_ok else 'DOWN'}",
    ]
    for service in ("bot", "reconciler", "analysis"):
        lines.append(f"{service} heartbeat: {_age(now, beats[service][0]) if service in beats else 'never'}")
    lines.append(f"gate: {gate}")
    lines.append(f"errors (1h): {errors_1h}")
    if purge_pending is not None:
        lines.append(f"vector purge queue: {purge_pending}")
    lines.append(f"backfill: {sum(1 for _, done, _ in channels if done)}/{len(channels)} channels done")
    for name, done, count in channels:
        lines.append(f"#{name}: {count} messages, {'backfill done' if done else 'backfilling'}")
    return "\n".join(lines)


async def load_channel_progress(conn: psycopg.AsyncConnection) -> list[tuple[str, bool, int]]:
    """Every in-scope channel, including one that never got a cursor because its fetch keeps failing."""
    rows = await (
        await conn.execute(
            "SELECT c.name, COALESCE(ic.backfill_complete, false),"
            " (SELECT count(*) FROM messages m WHERE m.channel_id = c.id)"
            " FROM channels c LEFT JOIN ingest_cursors ic ON ic.channel_id = c.id"
            " WHERE c.in_scope ORDER BY c.name"
        )
    ).fetchall()
    return [(name, done, int(count)) for name, done, count in rows]


def _qdrant_ok(url: str, api_key: str) -> bool:
    request = urllib.request.Request(f"{url}/readyz", headers={"api-key": api_key})
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status == 200
    except OSError:
        return False


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    @tree.command(name="health", description="Panoptibot ingestion and storage health (admins).")
    async def health(interaction: discord.Interaction) -> None:
        if not await enforce_command_access(interaction, services.settings, services.rate_limiter):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        now = datetime.now(UTC)
        db_ms = await services.db.ping()
        qdrant_ok = await asyncio.to_thread(
            _qdrant_ok, services.settings.qdrant_url, services.settings.qdrant_api_key
        )
        beats: dict[str, Any] = {}
        channels: list[tuple[str, bool, int]] = []
        gate = "unknown"
        purge_pending: int | None = None
        if db_ms is not None:
            try:
                async with services.db.connection() as conn:
                    beats = await read_beats(conn)
                    channels = await load_channel_progress(conn)
                    row = await load_gate(conn, services.scope.version)
                    gate = next_gate_action(
                        now=now, approved=services.scope.approved, notice_days=services.scope.notice_days,
                        notice_posted_at=row.notice_posted_at, content_enabled_at=row.content_enabled_at,
                    ).value
                purge_pending = await purge_queue_length(conn)
            except Exception as exc:
                services.logger.error(
                    "health_db_failed",
                    {"timestamp": now.isoformat(), "error": str(exc), "traceback": traceback.format_exc()},
                )
                db_ms, beats, channels, gate, purge_pending = None, {}, [], "unknown", None
        text = format_health(
            now=now, db_ms=db_ms, qdrant_ok=qdrant_ok, beats=beats, channels=channels,
            gate=gate, errors_1h=services.logger.errors_last_hour(), purge_pending=purge_pending,
        )
        if len(text) > 1900:
            text = text[:1900].rsplit("\n", 1)[0] + "\n(truncated)"
        await interaction.followup.send(f"```\n{text}\n```", ephemeral=True)
