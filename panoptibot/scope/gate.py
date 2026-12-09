from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Awaitable, Callable

import psycopg

from panoptibot.scope.policy import Scope, render_policy


class GateAction(StrEnum):
    WAIT_APPROVAL = "wait_approval"
    POST_NOTICE = "post_notice"
    WAIT_NOTICE = "wait_notice"
    ENABLE = "enable"
    OPEN = "open"


@dataclass(frozen=True, slots=True)
class GateRow:
    notice_posted_at: datetime | None
    content_enabled_at: datetime | None


def next_gate_action(
    *,
    now: datetime,
    approved: bool,
    notice_days: int,
    notice_posted_at: datetime | None,
    content_enabled_at: datetime | None,
) -> GateAction:
    if not approved:
        return GateAction.WAIT_APPROVAL
    if content_enabled_at is not None:
        return GateAction.OPEN
    if notice_posted_at is None:
        return GateAction.POST_NOTICE
    if now >= notice_posted_at + timedelta(days=notice_days):
        return GateAction.ENABLE
    return GateAction.WAIT_NOTICE


async def load_gate(conn: psycopg.AsyncConnection, version: int) -> GateRow:
    row = await (
        await conn.execute(
            "SELECT notice_posted_at, content_enabled_at FROM scope_state WHERE version = %s",
            (version,),
        )
    ).fetchone()
    return GateRow(*row) if row else GateRow(None, None)


async def advance_gate(
    conn: psycopg.AsyncConnection,
    scope: Scope,
    *,
    now: datetime,
    post_notice: Callable[[str], Awaitable[None]],
) -> GateAction:
    """Move the gate one step for the current scope version and return the action taken.
    Content is allowed when the result is ENABLE or OPEN; ENABLE means it just opened."""
    gate = await load_gate(conn, scope.version)
    action = next_gate_action(
        now=now,
        approved=scope.approved,
        notice_days=scope.notice_days,
        notice_posted_at=gate.notice_posted_at,
        content_enabled_at=gate.content_enabled_at,
    )
    if action is GateAction.POST_NOTICE:
        await post_notice(render_policy(scope))  # runtime splits it into messages
        await conn.execute(
            "INSERT INTO scope_state (version, notice_posted_at) VALUES (%s, %s)"
            " ON CONFLICT (version) DO UPDATE SET notice_posted_at = EXCLUDED.notice_posted_at",
            (scope.version, now),
        )
        if scope.notice_days > 0:
            return action
        action = GateAction.ENABLE  # zero-day notice: open in this same call
    if action is GateAction.ENABLE:
        await conn.execute(
            "UPDATE scope_state SET content_enabled_at = %s WHERE version = %s", (now, scope.version)
        )
    return action
