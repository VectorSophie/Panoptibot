from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
import json


@dataclass(slots=True)
class JsonlLogger:
    service_name: str
    base_dir: Path
    _recent: deque[float] = field(default_factory=deque)

    def error(self, event_name: str, payload: dict[str, object]) -> None:
        self._recent.append(monotonic())
        record = {"service": self.service_name, "event": event_name, **payload}
        target = self.base_dir / "errors" / f"{datetime.now(UTC):%Y-%m-%d}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab") as handle:
            handle.write(json.dumps(record, default=str).encode("utf-8") + b"\n")

    def errors_last_hour(self) -> int:
        cutoff = monotonic() - 3600
        while self._recent and self._recent[0] < cutoff:
            self._recent.popleft()
        return len(self._recent)


def cleanup_old_logs(logs_dir: Path, retention_days: int) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    removed = 0
    for path in logs_dir.rglob("*.jsonl"):
        if datetime.fromtimestamp(path.stat().st_mtime, tz=UTC) < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed
