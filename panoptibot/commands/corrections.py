"""Admin `/corrections` (spec 2, section 7): review audit proposals and correct the conversation graph directly.
Messages are named by id or jump link. Every correction is applied by `analysis.apply_correction` and reapplied
after every pipeline run, so it survives reruns and rebuilds. Replies are ephemeral."""
from __future__ import annotations

import traceback
from datetime import UTC, datetime
from typing import Awaitable, Callable

import discord
from discord import app_commands

from panoptibot.analysis import corrections as C
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.security import enforce_command_access

OUTCOMES = {"applied": "applied", "noop": "nothing to change (already so)", "obsolete": "its messages are gone",
            "rejected": "rejected"}


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    group = app_commands.Group(name="corrections", description="Review and correct the conversation graph (admins).")

    async def run(interaction: discord.Interaction, work: Callable[..., Awaitable[str]]) -> None:
        if not await enforce_command_access(interaction, services.settings, services.rate_limiter):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with services.db.connection() as conn:
                text = await work(conn)
        except C.CorrectionError as exc:
            text = f"Not applied: {exc}"
        except Exception as exc:
            services.logger.error("corrections_failed", {"timestamp": datetime.now(UTC).isoformat(),
                                                         "error": str(exc), "traceback": traceback.format_exc()})
            text = "The analysis store is not available right now."
        await interaction.followup.send(text[:1990], ephemeral=True)

    def direct(interaction: discord.Interaction, op: str, build: Callable[[], dict]):
        async def work(conn) -> str:
            cid, outcome = await C.create(conn, op, build(), author_id=interaction.user.id)
            return f"Correction #{cid} ({op}): {OUTCOMES.get(outcome, outcome)}."
        return work

    @group.command(name="list", description="Open proposals from the audit, oldest first.")
    async def list_(interaction: discord.Interaction) -> None:
        async def work(conn) -> str:
            cards, total = await C.pending(conn)
            if not cards:
                return "No open proposals."
            body = "\n\n".join(C.render(card, interaction.guild_id or 0) for card in cards)
            return f"{total} open proposal(s).\n\n{body}"
        await run(interaction, work)

    @group.command(name="accept", description="Accept and apply a proposal.")
    async def accept(interaction: discord.Interaction, proposal: int) -> None:
        async def work(conn) -> str:
            return f"Proposal #{proposal}: {OUTCOMES.get(o := await C.decide(conn, proposal, True, interaction.user.id), o)}."
        await run(interaction, work)

    @group.command(name="reject", description="Reject a proposal.")
    async def reject(interaction: discord.Interaction, proposal: int) -> None:
        async def work(conn) -> str:
            await C.decide(conn, proposal, False, interaction.user.id)
            return f"Proposal #{proposal}: rejected."
        await run(interaction, work)

    @group.command(name="merge", description="Merge two conversations of one channel, named by a message in each.")
    async def merge(interaction: discord.Interaction, first: str, second: str) -> None:
        await run(interaction, direct(interaction, "merge", lambda: {"a": one(first), "b": one(second)}))

    @group.command(name="split", description="Move messages out of a conversation into a new one.")
    @app_commands.describe(member="a message that stays", leaving="messages that leave (ids or links)")
    async def split(interaction: discord.Interaction, member: str, leaving: str) -> None:
        await run(interaction, direct(interaction, "split", lambda: {"member": one(member), "leaving": C.message_ids(leaving)}))

    @group.command(name="move", description="Move messages into the conversation of a target message.")
    @app_commands.describe(messages="messages to move (ids or links)", target="a message of the target conversation")
    async def move(interaction: discord.Interaction, messages: str, target: str) -> None:
        await run(interaction, direct(interaction, "move", lambda: {"messages": C.message_ids(messages), "target": one(target)}))

    @group.command(name="relate", description="Record a relation between two conversations.")
    @app_commands.choices(kind=[app_commands.Choice(name=k.replace("_", " "), value=k) for k in C.RELATION_KINDS])
    async def relate(interaction: discord.Interaction, earlier: str, later: str, kind: app_commands.Choice[str]) -> None:
        await run(interaction, direct(interaction, "relate", lambda: {"a": one(earlier), "b": one(later), "kind": kind.value}))

    @group.command(name="unrelate", description="Remove and suppress a relation between two conversations.")
    async def unrelate(interaction: discord.Interaction, first: str, second: str) -> None:
        await run(interaction, direct(interaction, "unrelate", lambda: {"a": one(first), "b": one(second)}))

    @group.command(name="keep", description="Mark a conversation as checked, which quiets the audit until it grows.")
    async def keep(interaction: discord.Interaction, member: str) -> None:
        await run(interaction, direct(interaction, "keep", lambda: {"member": one(member)}))

    tree.add_command(group)


def one(text: str) -> int:
    ids = C.message_ids(text)
    if len(ids) != 1:
        raise C.CorrectionError("name exactly one message")
    return ids[0]

