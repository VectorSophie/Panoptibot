from __future__ import annotations

from typing import Any, AsyncIterator
import logging

import discord

from panoptibot.ingest.facts import (
    AuthorFacts,
    ChannelFacts,
    FetchedMessage,
    FetchedReaction,
    MessageFacts,
)
from panoptibot.scope.policy import Scope

log = logging.getLogger(__name__)


def channel_facts(channel: Any) -> ChannelFacts:
    parent = getattr(channel, "parent", None)  # threads only
    return ChannelFacts(
        id=channel.id,
        name=getattr(channel, "name", None) or str(channel.id),
        kind=type(channel).__name__,
        parent_id=getattr(channel, "parent_id", None),
        category_id=getattr(parent if parent is not None else channel, "category_id", None),
    )


def author_facts(user: Any) -> AuthorFacts:
    return AuthorFacts(
        id=user.id,
        display_name=getattr(user, "display_name", None) or user.name,
        is_bot=bool(user.bot),
    )


def message_facts(message: Any) -> MessageFacts:
    return MessageFacts(
        id=message.id,
        channel_id=message.channel.id,
        author=author_facts(message.author),
        created_at=message.created_at,
        edited_at=message.edited_at,
        reply_to_id=message.reference.message_id if message.reference else None,
        mention_ids=tuple(user.id for user in message.mentions),
        attachment_meta=tuple(
            {"filename": a.filename, "content_type": a.content_type, "size": a.size}
            for a in message.attachments
        ),
        sticker_ids=tuple(sticker.id for sticker in message.stickers),
        content=message.content or "",
        raw={
            "type": message.type.value,
            "flags": message.flags.value,
            "embeds": [embed.to_dict() for embed in message.embeds],
        },
    )


def _users_fetcher(reaction: Any):
    async def fetch() -> list[AuthorFacts]:
        return [author_facts(user) async for user in reaction.users(limit=None)]

    return fetch


def fetched_message(message: Any) -> FetchedMessage:
    return FetchedMessage(
        facts=message_facts(message),
        reactions=tuple(
            FetchedReaction(emoji=str(r.emoji), count=r.count, fetch_users=_users_fetcher(r))
            for r in message.reactions
        ),
    )


class DiscordHistorySource:
    def __init__(self, client: discord.Client, scope: Scope) -> None:
        self.client = client
        self.scope = scope

    async def channels(self) -> list[ChannelFacts]:
        guild = self.client.get_guild(self.scope.guild_id)
        if guild is None:
            return []
        found: list[ChannelFacts] = []
        for channel_id in sorted(self.scope.include):
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue
            if isinstance(channel, discord.abc.Messageable):
                found.append(channel_facts(channel))
            if isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
                threads = list(channel.threads)
                try:
                    async for thread in channel.archived_threads(limit=None):
                        threads.append(thread)
                except discord.HTTPException as exc:  # e.g. no Read Message History: skip its archive only
                    log.warning("archived threads unavailable for channel %s: %s", channel_id, exc)
                found.extend(channel_facts(thread) for thread in threads)
        return found

    async def history(
        self, channel_id: int, *, before: int | None = None, after: int | None = None
    ) -> AsyncIterator[FetchedMessage]:
        channel = self.client.get_channel(channel_id) or await self.client.fetch_channel(channel_id)
        kwargs: dict[str, Any] = {"limit": None}
        if after is not None:
            kwargs.update(after=discord.Object(id=after), oldest_first=True)
        elif before is not None:
            kwargs.update(before=discord.Object(id=before), oldest_first=False)
        async for message in channel.history(**kwargs):
            yield fetched_message(message)
