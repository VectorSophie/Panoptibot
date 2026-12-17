from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib


class ScopeError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Scope:
    version: int
    approved: bool
    guild_id: int
    announce_channel_id: int
    notice_days: int
    include: frozenset[int]
    exclude_categories: frozenset[int]
    locations: tuple[str, ...]
    external_apis: bool
    publish_model_weights: bool


def _flag(table: dict, key: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):  # bool("false") is True: never coerce a safety flag
        raise ScopeError(f"{key} must be true or false (a real boolean, not a string)")
    return value


def load_scope(path: Path) -> Scope:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    channels = data.get("channels", {})
    processing = data.get("processing", {})
    scope = Scope(
        version=int(data["version"]),
        approved=_flag(data, "approved", False),
        guild_id=int(data.get("guild_id", 0)),
        announce_channel_id=int(data.get("announce_channel_id", 0)),
        notice_days=int(data.get("notice_days", 7)),
        include=frozenset(int(x) for x in channels.get("include", [])),
        exclude_categories=frozenset(int(x) for x in channels.get("exclude_categories", [])),
        locations=tuple(str(x) for x in processing.get("locations", [])),
        external_apis=_flag(processing, "external_apis", False),
        publish_model_weights=_flag(processing, "publish_model_weights", False),
    )
    if scope.external_apis or scope.publish_model_weights:
        raise ScopeError("external_apis and publish_model_weights must stay false (spec 1 §7.2)")
    if scope.notice_days < 0:
        raise ScopeError("notice_days must be 0 or more")
    if scope.guild_id == 0 or scope.announce_channel_id == 0:
        raise ScopeError("set guild_id and announce_channel_id in scope.toml")
    if scope.approved and not scope.include:
        raise ScopeError("an approved scope must include at least one channel")
    return scope


def channel_in_scope(
    scope: Scope, *, channel_id: int, parent_id: int | None, category_id: int | None
) -> bool:
    if category_id is not None and category_id in scope.exclude_categories:
        return False
    return channel_id in scope.include or (parent_id is not None and parent_id in scope.include)


def content_state_for(*, gate_open: bool, author_is_bot: bool, author_opted_out: bool) -> str:
    if author_is_bot or author_opted_out:
        return "withheld"
    return "stored" if gate_open else "pending"


def render_policy(scope: Scope) -> str:
    notice = (
        "immediately after this notice"
        if scope.notice_days == 0
        else f"{scope.notice_days} days after this notice"
    )
    channels = ", ".join(f"<#{cid}>" for cid in sorted(scope.include)) or "none yet"
    return "\n".join(
        [
            f"**Panoptibot data scope, v{scope.version}**",
            "Panoptibot is this server's cultural observatory and memory. This is exactly what it does with messages.",
            "",
            "**Collected:** messages, edits, deletions, reactions, replies, mentions, attachment info "
            "(files are never downloaded), channel and member names.",
            f"**Only in:** {channels} (and their threads).",
            "**Never collected:** DMs, voice, online status, other channels, bots' message text, "
            "or the text of anyone who opts out.",
            f"**Processed on:** {', '.join(scope.locations)}: our own machines, over Tailscale. "
            "No outside AI services.",
            "**Models:** trained privately on in-scope messages; weights are never published. Deleted "
            "messages and opted-out members are dropped from the next retrain (already-trained weights "
            "aren't unlearned before then).",
            "**Deleting a message** removes it from Panoptibot immediately if the bot is online, "
            "otherwise within a week.",
            "**Derived data:** conversation groupings, titles and search entries made from messages are "
            "deleted or regenerated along with those messages.",
            "**Opt out any time:** `/privacy optout` purges the text of everything you wrote and "
            "removes you from all per-person features. `/privacy optin` reverses it.",
            f"Text collection starts {notice}.",
        ]
    )


def split_message(text: str, limit: int = 2000) -> list[str]:
    """Split text into chunks of at most `limit` characters (Discord's message cap). Breaks at a
    newline, or inside an over-long line at ", ", and only hard-cuts a piece with neither."""
    chunks: list[str] = []
    while len(text) > limit:
        window = text[: limit + 1]
        cut = window.rfind("\n")
        if cut <= 0:
            comma = window[:limit].rfind(", ")
            cut = comma + 1 if comma > 0 else limit  # keep the comma on the left chunk
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n ")
    if text:
        chunks.append(text)
    return chunks
