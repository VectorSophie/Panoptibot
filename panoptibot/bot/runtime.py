from __future__ import annotations

import asyncio
import contextlib
import functools
from datetime import UTC, datetime
from typing import Any
import traceback

import discord

from panoptibot.analysis.vectors import delete_points, drain_vector_purge
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import cleanup_old_logs
from panoptibot.ingest import store
from panoptibot.ingest.discord_adapter import DiscordHistorySource, author_facts
from panoptibot.ingest.reconciler import Reconciler
from panoptibot.ops.heartbeat import beat
from panoptibot.scope.gate import GateAction, advance_gate
from panoptibot.scope.policy import split_message

HEARTBEAT_SECONDS = 60
RECONCILE_SECONDS = 30 * 60
MAINTENANCE_SECONDS = 24 * 60 * 60
VECTOR_PURGE_SECONDS = 5 * 60


class Runtime:
    """Background loops. Every loop survives any exception: log, wait, try again."""

    def __init__(self, client: discord.Client, services: ServiceContainer) -> None:
        self.client = client
        self.services = services
        self.reconciler = Reconciler(
            services.db,
            DiscordHistorySource(client, services.scope),
            services.scope,
            gate_open=lambda: services.gate_open,
            beat=self._beat_reconciler,
        )
        self._db_up = True

    def start(self) -> list[asyncio.Task[None]]:
        return [
            asyncio.create_task(self._heartbeat_loop()),
            asyncio.create_task(self._reconcile_loop()),
            asyncio.create_task(self._maintenance_loop()),
            asyncio.create_task(self._vector_purge_loop()),
        ]

    def _log(self, event: str, exc: BaseException) -> None:
        self.services.logger.error(
            event,
            {"timestamp": datetime.now(UTC).isoformat(), "error": str(exc), "traceback": traceback.format_exc()},
        )

    async def _beat_reconciler(self, details: dict[str, Any]) -> None:
        try:
            async with self.services.db.connection() as conn:
                await beat(conn, "reconciler", details)
        except Exception as exc:
            self._log("reconciler_beat_failed", exc)

    async def _heartbeat_loop(self) -> None:
        while True:
            latency = await self.services.db.ping()
            if latency is None:
                self._db_up = False
            else:
                if not self._db_up:
                    self.services.wake.set()  # DB is back: repair the gap now, not in 30 min
                self._db_up = True
                try:
                    async with self.services.db.connection() as conn:
                        await beat(conn, "bot", {
                            "latency_ms": round(latency, 1),
                            "gate_open": self.services.gate_open,
                            "errors_1h": self.services.logger.errors_last_hour(),
                        })
                except Exception as exc:
                    self._log("bot_beat_failed", exc)
            await asyncio.sleep(HEARTBEAT_SECONDS)

    async def _post_notice(self, text: str) -> None:
        channel = self.client.get_channel(self.services.scope.announce_channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(self.services.scope.announce_channel_id)
        for chunk in split_message(text):  # Discord caps a message at 2000 characters
            await channel.send(chunk)

    async def _reconcile_once(self) -> None:
        # The gate and the reconcile fail independently: a notice that cannot be posted
        # must not stop history ingestion.
        try:
            async with self.services.db.connection() as conn:
                action = await advance_gate(
                    conn, self.services.scope, now=datetime.now(UTC), post_notice=self._post_notice
                )
            self.services.gate_open = action in (GateAction.ENABLE, GateAction.OPEN)
            if action is GateAction.ENABLE:
                self.services.force_verify = True  # content fill, once, when the gate opens
        except Exception as exc:
            self._log("gate_failed", exc)
        try:
            force = self.services.force_verify
            self.services.force_verify = False
            summary = await self.reconciler.run_once(force_verify=force)
            if summary.failed:
                self.services.logger.error(
                    "reconcile_channels_failed",
                    {"timestamp": datetime.now(UTC).isoformat(), "channel_ids": summary.failed},
                )
        except Exception as exc:
            self._log("reconcile_failed", exc)

    async def _reconcile_loop(self) -> None:
        await self.client.wait_until_ready()
        while True:
            self.services.wake.clear()  # before the tick, so a wake set during it is kept
            await self._reconcile_once()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.services.wake.wait(), timeout=RECONCILE_SECONDS)

    async def _maintenance_loop(self) -> None:
        while True:
            try:
                cleanup_old_logs(self.services.settings.logs_dir, self.services.settings.log_retention_days)
            except Exception as exc:
                self._log("maintenance_failed", exc)
            await asyncio.sleep(MAINTENANCE_SECONDS)

    async def _vector_purge_loop(self) -> None:
        settings = self.services.settings
        delete = functools.partial(delete_points, settings.qdrant_url, settings.qdrant_api_key)
        while True:
            try:
                await drain_vector_purge(self.services.db, delete)
            except Exception as exc:  # Qdrant or Postgres down: the queue keeps the points until the next try
                self._log("vector_purge_failed", exc)
            await asyncio.sleep(VECTOR_PURGE_SECONDS)

    async def sync_members(self, guild: discord.Guild) -> None:
        try:
            async with self.services.db.connection() as conn:
                for member in guild.members:
                    await store.upsert_member(conn, author_facts(member), joined_at=member.joined_at)
        except Exception as exc:
            self._log("member_sync_failed", exc)
