from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
import json
import urllib.request

BOT_STALE = timedelta(minutes=15)
RECONCILER_STALE = timedelta(hours=2)
ANALYSIS_STALE = timedelta(hours=26)  # nightly run plus slack
ERROR_LIMIT = 20

Beats = dict[str, tuple[datetime, dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    failing: bool
    detail: str


def _staleness(now: datetime, beats: Beats, service: str, limit: timedelta) -> Check:
    if service not in beats:
        return Check(service, True, f"{service} has never sent a heartbeat")
    age = now - beats[service][0]
    minutes = int(age.total_seconds() // 60)
    return Check(service, age > limit, f"{service} heartbeat {minutes} min ago")


def evaluate(now: datetime, beats: Beats | None) -> list[Check]:
    if beats is None:
        return [Check("database", True, "Postgres is unreachable from the GPU host (bot host down?)")]
    errors = int(beats.get("bot", (now, {}))[1].get("errors_1h", 0))
    checks = [
        Check("database", False, "reachable"),
        _staleness(now, beats, "bot", BOT_STALE),
        _staleness(now, beats, "reconciler", RECONCILER_STALE),
        Check("errors", errors > ERROR_LIMIT, f"{errors} errors in the last hour"),
    ]
    if "analysis" in beats:  # checked once the pipeline has run, so nothing alerts before it is deployed
        checks.append(_staleness(now, beats, "analysis", ANALYSIS_STALE))
    return checks


def transitions(
    checks: list[Check], previously_failing: set[str]
) -> tuple[list[Check], list[Check], set[str]]:
    known = {c.name for c in checks}
    new = [c for c in checks if c.failing and c.name not in previously_failing]
    recovered = [c for c in checks if not c.failing and c.name in previously_failing]
    still_failing = {c.name for c in checks if c.failing} | (previously_failing - known)
    return new, recovered, still_failing


def format_alert(new: list[Check], recovered: list[Check]) -> str | None:
    if not new and not recovered:
        return None
    lines = [f"Problem: {c.detail}" for c in new]
    lines += [f"Recovered: {c.detail}" for c in recovered]
    return "\n".join(lines)


def post_webhook(url: str, text: str) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps({"content": text}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "panoptibot-watchdog/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10):
        pass
