from __future__ import annotations

import traceback
from datetime import UTC, datetime

import discord
from discord import app_commands

from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.security import enforce_user_command_access
from panoptibot.ingest import store
from panoptibot.ingest.discord_adapter import author_facts
from panoptibot.scope.policy import render_policy, split_message

DB_DOWN = "Panoptibot's database is unavailable right now. Please try again later."


def _log_db_error(services: ServiceContainer, event: str, exc: BaseException) -> None:
    services.logger.error(
        event,
        {"timestamp": datetime.now(UTC).isoformat(), "error": str(exc), "traceback": traceback.format_exc()},
    )


def opt_status_line(opted_out_at: datetime | None) -> str:
    if opted_out_at is None:
        return "**You:** collected under this policy. `/privacy optout` to stop."
    return f"**You:** opted out since {opted_out_at:%Y-%m-%d}. `/privacy optin` to resume."


class ConfirmView(discord.ui.View):
    def __init__(self, user_id: int) -> None:
        super().__init__(timeout=60)
        self.user_id = user_id
        self.confirmed = False
        self.interaction: discord.Interaction | None = None  # the command interaction, set after sending

    async def on_timeout(self) -> None:
        if self.interaction is not None:
            try:
                await self.interaction.edit_original_response(content="Confirmation expired. Nothing changed.", view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Yes, opt me out", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            return
        self.confirmed = True
        self.stop()
        await interaction.response.edit_message(content="Opting you out...", view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            return
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing changed.", view=None)


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    group = app_commands.Group(name="privacy", description="What Panoptibot collects, and opting out.")

    @group.command(name="show", description="Show Panoptibot's data policy and your status.")
    async def show(interaction: discord.Interaction) -> None:
        if not await enforce_user_command_access(interaction, services.rate_limiter):
            return
        await interaction.response.defer(ephemeral=True)
        status = "**You:** status unavailable (database down)."
        try:
            async with services.db.connection() as conn:
                row = await (
                    await conn.execute("SELECT opted_out_at FROM members WHERE id = %s", (interaction.user.id,))
                ).fetchone()
            status = opt_status_line(row[0] if row else None)
        except Exception as exc:
            _log_db_error(services, "privacy_show_failed", exc)
        for chunk in split_message(f"{render_policy(services.scope)}\n\n{status}"):
            await interaction.followup.send(chunk, ephemeral=True)

    @group.command(name="optout", description="Stop collection and purge the text of your messages.")
    async def optout(interaction: discord.Interaction) -> None:
        if not await enforce_user_command_access(interaction, services.rate_limiter):
            return
        view = ConfirmView(interaction.user.id)
        await interaction.response.send_message(
            "This purges the text of everything you've written from Panoptibot and removes you from "
            "all per-person features. Continue?",
            view=view,
            ephemeral=True,
        )
        view.interaction = interaction
        await view.wait()
        if not view.confirmed:
            return
        try:
            async with services.db.connection() as conn:
                purged = await store.set_opt_out(conn, author_facts(interaction.user), True, at=datetime.now(UTC))
        except Exception as exc:
            _log_db_error(services, "privacy_optout_failed", exc)
            await interaction.followup.send(DB_DOWN, ephemeral=True)
            return
        await interaction.followup.send(
            f"Done. You're opted out and the text of {purged} messages was purged.", ephemeral=True
        )

    @group.command(name="optin", description="Resume collection of your messages.")
    async def optin(interaction: discord.Interaction) -> None:
        if not await enforce_user_command_access(interaction, services.rate_limiter):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            async with services.db.connection() as conn:
                await store.set_opt_out(conn, author_facts(interaction.user), False, at=datetime.now(UTC))
        except Exception as exc:
            _log_db_error(services, "privacy_optin_failed", exc)
            await interaction.followup.send(DB_DOWN, ephemeral=True)
            return
        services.force_verify = True  # refill past content on the next pass
        services.wake.set()
        await interaction.followup.send(
            "Welcome back. Collection resumes now; past messages are refilled shortly.", ephemeral=True
        )

    tree.add_command(group)
