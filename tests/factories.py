from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from panoptibot.ingest.facts import (
    AuthorFacts,
    ChannelFacts,
    FetchedMessage,
    FetchedReaction,
    MessageFacts,
)
from panoptibot.scope.policy import Scope

BASE = datetime(2026, 1, 1, tzinfo=UTC)
CHANNEL = ChannelFacts(id=100, name="general", kind="TextChannel", parent_id=None, category_id=1)


def make_scope(**overrides: object) -> Scope:
    scope = Scope(
        version=1,
        approved=True,
        guild_id=1,
        announce_channel_id=2,
        notice_days=7,
        include=frozenset({100}),
        exclude_categories=frozenset({900}),
        locations=("bot-host", "gpu-host"),
        external_apis=False,
        publish_model_weights=False,
    )
    return replace(scope, **overrides)


def make_author(id: int = 10, name: str = "alice", bot: bool = False) -> AuthorFacts:
    return AuthorFacts(id=id, display_name=name, is_bot=bot)


def make_message(
    id: int,
    *,
    channel_id: int = 100,
    author: AuthorFacts | None = None,
    content: str = "hello",
    edited_at: datetime | None = None,
) -> MessageFacts:
    return MessageFacts(
        id=id,
        channel_id=channel_id,
        author=author or make_author(),
        created_at=BASE + timedelta(minutes=id),
        edited_at=edited_at,
        reply_to_id=None,
        mention_ids=(),
        attachment_meta=(),
        sticker_ids=(),
        content=content,
        raw={"type": 0, "embeds": []},
    )


def make_reaction(emoji: str, users: list[AuthorFacts]) -> FetchedReaction:
    async def fetch() -> list[AuthorFacts]:
        return list(users)

    return FetchedReaction(emoji=emoji, count=len(users), fetch_users=fetch)


def make_fetched(
    id: int,
    *,
    channel_id: int = 100,
    content: str = "hello",
    reactions: tuple[FetchedReaction, ...] = (),
) -> FetchedMessage:
    return FetchedMessage(
        facts=make_message(id, channel_id=channel_id, content=content), reactions=reactions
    )
