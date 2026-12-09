from __future__ import annotations

import discord
from discord import app_commands

from panoptibot.bot.config import load_settings
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.commands import help as help_command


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
        )

    async def setup_hook(self) -> None:
        help_command.register(self.tree, self.services)
        await self._sync_commands()

    async def _sync_commands(self) -> None:
        guild_id = self.services.settings.guild_id
        if guild_id is None:
            await self.tree.sync()
            return
        guild = discord.Object(id=guild_id)
        existing = list(self.tree.get_commands())
        self.tree.clear_commands(guild=None)
        await self.tree.sync()
        for command in existing:
            self.tree.add_command(command)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)


def run() -> None:
    client = PanoptibotClient()
    client.run(client.services.settings.discord_token, log_handler=None)


if __name__ == "__main__":
    run()
