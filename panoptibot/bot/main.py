from __future__ import annotations

import asyncio
import contextlib

import discord
from discord import app_commands

from panoptibot.bot.config import load_settings
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.commands import corrections as corrections_command, health as health_command, help as help_command, privacy as privacy_command, recall as recall_command
from panoptibot.db.database import Database
from panoptibot.bot.runtime import Runtime
from panoptibot.ingest import live
from panoptibot.scope.policy import load_scope


class PanoptibotClient(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        settings = load_settings()
        self.services = ServiceContainer(
            settings=settings,
            logger=JsonlLogger(service_name="panoptibot", base_dir=settings.logs_dir),
            rate_limiter=SlidingWindowRateLimiter(
                limit=settings.command_rate_limit_count,
                window_seconds=settings.command_rate_limit_window,
            ),
            db=Database(settings.database_url),
            scope=load_scope(settings.scope_path),
        )
        self.runtime = Runtime(self, self.services)
        self._tasks: list[asyncio.Task[None]] = []

    async def setup_hook(self) -> None:
        health_command.register(self.tree, self.services)
        privacy_command.register(self.tree, self.services)
        help_command.register(self.tree, self.services)
        corrections_command.register(self.tree, self.services)
        recall_command.register(self.tree, self.services)
        await self._sync_commands()
        self._tasks = self.runtime.start()

    async def on_ready(self) -> None:
        guild = self.get_guild(self.services.scope.guild_id)
        if guild is not None:
            await self.runtime.sync_members(guild)

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await super().close()

    async def _sync_commands(self) -> None:
        guild = discord.Object(id=self.services.scope.guild_id)
        existing = list(self.tree.get_commands())
        self.tree.clear_commands(guild=None)
        await self.tree.sync()
        for command in existing:
            self.tree.add_command(command)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    # --- live ingestion -------------------------------------------------
    async def on_message(self, message: discord.Message) -> None:
        await live.on_message(self.services, message)

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        await live.on_message_edit(self.services, payload)

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await live.on_message_delete(self.services, payload, self.get_channel(payload.channel_id))

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        await live.on_bulk_delete(self.services, payload, self.get_channel(payload.channel_id))

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await live.on_reaction_add(self.services, payload, self.get_channel(payload.channel_id))

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await live.on_reaction_remove(self.services, payload, self.get_channel(payload.channel_id))

    async def on_raw_reaction_clear(self, payload: discord.RawReactionClearEvent) -> None:
        await live.on_reaction_clear(self.services, payload, self.get_channel(payload.channel_id), None)

    async def on_raw_reaction_clear_emoji(self, payload: discord.RawReactionClearEmojiEvent) -> None:
        await live.on_reaction_clear(
            self.services, payload, self.get_channel(payload.channel_id), str(payload.emoji)
        )

    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await live.on_channel_delete(self.services, channel.guild.id, channel.id)

    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent) -> None:
        await live.on_channel_delete(self.services, payload.guild_id, payload.thread_id)

    async def on_member_join(self, member: discord.Member) -> None:
        await live.on_member_join(self.services, member)

    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        await live.on_member_update(self.services, after)

    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent) -> None:
        await live.on_member_remove(self.services, payload)


def run() -> None:
    client = PanoptibotClient()
    client.run(client.services.settings.discord_token, log_handler=None)


if __name__ == "__main__":
    run()
