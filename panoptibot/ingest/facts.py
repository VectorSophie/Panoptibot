from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

DISCORD_EPOCH_MS = 1420070400000


def snowflake_at(dt: datetime) -> int:
    """Smallest Discord snowflake for a timestamp; ids below it were created before `dt`."""
    return (int(dt.timestamp() * 1000) - DISCORD_EPOCH_MS) << 22


@dataclass(frozen=True, slots=True)
class ChannelFacts:
    id: int
    name: str
    kind: str
    parent_id: int | None
    category_id: int | None


@dataclass(frozen=True, slots=True)
class AuthorFacts:
    id: int
    display_name: str
    is_bot: bool


@dataclass(frozen=True, slots=True)
class MessageFacts:
    id: int
    channel_id: int
    author: AuthorFacts
    created_at: datetime
    edited_at: datetime | None
    reply_to_id: int | None
    mention_ids: tuple[int, ...]
    attachment_meta: tuple[dict[str, Any], ...]
    sticker_ids: tuple[int, ...]
    content: str
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FetchedReaction:
    emoji: str
    count: int
    fetch_users: Callable[[], Awaitable[list[AuthorFacts]]]


@dataclass(frozen=True, slots=True)
class FetchedMessage:
    facts: MessageFacts
    reactions: tuple[FetchedReaction, ...]
