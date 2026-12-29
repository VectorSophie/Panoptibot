"""Admin `/recall` (spec 2, section 8): find past conversations by meaning. Results are cards with quotes read live
from v_messages, jump links, and links to conversations related by explicit replies or judged relations. Ordered
by similarity only. Ephemeral, admin channel only."""
from __future__ import annotations

import time
import traceback
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands

from panoptibot.analysis import recall as R
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.security import enforce_command_access

DESCRIPTION_MAX = 1300


def _date(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        raise R.Unavailable(f"dates are YYYY-MM-DD, not {text[:20]!r}") from None


def render(card: R.Card, guild: int) -> discord.Embed:
    title = card.title or "untitled"
    if card.subtopic_title:
        title = f"{card.subtopic_title} (in: {title})"
    span = f"<t:{int(card.start.timestamp())}:d>"
    if card.end - card.start > timedelta(hours=20):
        span += f" to <t:{int(card.end.timestamp())}:d>"
    lines = [f"#{card.channel_name} · {span} · {card.size} messages · {card.participants} people · "
             f"[start]({R.jump(guild, card.channel, card.first)})"]
    for quote in card.quotes:
        lines.append("")
        for line in quote:
            text = discord.utils.escape_markdown(line.text.replace("\n", " "))
            entry = f"**{discord.utils.escape_markdown(line.author)}**: {text} [↗]({R.jump(guild, line.channel, line.id)})"
            lines.append(f"> {entry}" if line.hit else entry)
    if card.related:
        lines.append("")
        lines.append("related: " + " · ".join(f"[{how}: {t or 'untitled'}]({R.jump(guild, ch, m)})"
                                              for how, t, ch, m in card.related))
    description = "\n".join(lines)
    if len(description) > DESCRIPTION_MAX:
        description = description[:DESCRIPTION_MAX].rsplit("\n", 1)[0] + "\n…"
    return discord.Embed(title=title[:250], description=description)


def register(tree: app_commands.CommandTree[discord.Client], services: ServiceContainer) -> None:
    @tree.command(name="recall", description="Find past conversations by meaning (admins).")
    @app_commands.describe(query="what you are looking for, in your own words",
                           granularity="whole conversations (default) or their subtopics",
                           channel="only this channel and its threads", since="YYYY-MM-DD", until="YYYY-MM-DD")
    @app_commands.choices(granularity=[app_commands.Choice(name="conversation", value="conversation"),
                                       app_commands.Choice(name="subtopic", value="subtopic")])
    async def recall(interaction: discord.Interaction, query: str,
                     granularity: app_commands.Choice[str] | None = None,
                     channel: discord.TextChannel | None = None, since: str | None = None,
                     until: str | None = None) -> None:
        if not await enforce_command_access(interaction, services.settings, services.rate_limiter):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        settings = services.settings
        t0 = time.monotonic()
        stats: dict = {"rerank": "off" if not settings.recall_rerank else "not reached"}

        def metric(result: str, cards: int = 0) -> None:     # counts and timings only: never the query
            services.logger.metric("recall", {"timestamp": datetime.now(UTC).isoformat(), "result": result,
                                              "cards": cards, "seconds": round(time.monotonic() - t0, 2), **stats})
        try:
            if not settings.embed_url:
                raise R.Unavailable("no embedding endpoint is configured (EMBED_URL)")
            start, end = _date(since), _date(until)
            vector = await R.embed_query(settings.embed_url, settings.embed_token, query)
            async with services.db.connection() as conn:
                members = [n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall()]
                hint = R.hints(query, members, datetime.now(ZoneInfo(settings.server_tz)))
                reranker, outcome = None, []
                if settings.recall_rerank:
                    async def reranker(groups):
                        out, how = await R.rerank(settings.embed_url, settings.embed_token, query, groups,
                                                  settings.recall_rerank_timeout)
                        outcome.append(how)
                        return out, how
                cards = await R.recall(conn, vector, settings.qdrant_url, settings.qdrant_api_key,
                                       granularity.value if granularity else "conversation",
                                       channel.id if channel else None, start, end, hint or None, reranker,
                                       stats)
                analysed, total = await R.coverage(conn)
        except R.Unavailable as exc:
            metric("unavailable")
            await interaction.followup.send(f"Recall is not available: {exc}.", ephemeral=True)
            return
        except Exception as exc:
            metric("failed")
            services.logger.error("recall_failed", {"timestamp": datetime.now(UTC).isoformat(),
                                                    "error": str(exc), "traceback": traceback.format_exc()})
            await interaction.followup.send("Recall is not available: the analysis store failed.", ephemeral=True)
            return
        note = f"Covers {analysed} of {total} channels and threads so far."
        if hint and hint.applied:
            note += f" Narrowed by your wording to: {hint.describe()}."
        if outcome:
            note += f" Experimental reranking: {outcome[0]}."
        if not cards:
            await interaction.followup.send(f"Nothing found. {note}", ephemeral=True)
        else:
            await interaction.followup.send(note, embeds=[render(c, interaction.guild_id or 0) for c in cards],
                                            ephemeral=True)
        metric("ok", len(cards))        # after the reply is sent: the latency the admin saw
