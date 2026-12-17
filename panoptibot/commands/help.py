from __future__ import annotations

import discord
from discord import app_commands

from panoptibot.bot.context import ServiceContainer

HELP_TEXT = """**Panoptibot**: this server's cultural observatory and memory.

**Everyone**
- `/privacy show`: what Panoptibot collects, where it's processed, and your status
- `/privacy optout`: stop collection and purge the text of your messages
- `/privacy optin`: resume collection

**Admins** (admin channel)
- `/health`: storage, ingestion, heartbeat and gate status
- `/recall`: find past conversations by meaning, with quotes and jump links
- `/corrections`: review audit proposals; merge, split, move, relate or unrelate conversations

More is coming once the archive is rebuilt: lore, chronicle, the weekly observer."""


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    @tree.command(name="help", description="What Panoptibot can do.")
    async def help_command(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(HELP_TEXT, ephemeral=True)
