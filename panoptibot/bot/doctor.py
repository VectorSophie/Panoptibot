from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DoctorResult:
    name: str
    ok: bool
    detail: str


def check_writable_directory(name: str, path: Path) -> DoctorResult:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".panoptibot-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        return DoctorResult(name, False, str(exc))
    return DoctorResult(name, True, str(path))


def check_scope(path: Path) -> DoctorResult:
    from panoptibot.scope.policy import ScopeError, load_scope

    try:
        scope = load_scope(path)
    except (OSError, KeyError, ValueError, ScopeError) as exc:
        return DoctorResult("scope", False, f"{path}: {exc}")
    state = "approved" if scope.approved else "NOT approved (metadata only)"
    return DoctorResult("scope", True, f"v{scope.version}, {len(scope.include)} channels, {state}")


async def check_database(url: str) -> DoctorResult:
    from panoptibot.db.database import Database

    latency = await Database(url).ping()
    if latency is None:
        return DoctorResult("database", False, "unreachable")
    return DoctorResult("database", True, f"{latency:.1f} ms")
