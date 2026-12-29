from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
import json
import sys


@dataclass(slots=True)
class JsonlLogger:
    service_name: str
    base_dir: Path
    _recent: deque[float] = field(default_factory=deque)

    def error(self, event_name: str, payload: dict[str, object]) -> None:
        self._recent.append(monotonic())
        self._write("errors", event_name, payload)

    def metric(self, event_name: str, payload: dict[str, object]) -> None:
        """One record under logs/metrics/, for aggregates (counts and timings only, never message or query text)."""
        self._write("metrics", event_name, payload)

    def _write(self, kind: str, event_name: str, payload: dict[str, object]) -> None:
        record = {"service": self.service_name, "event": event_name, **payload}
        line = json.dumps(record, default=str)
        target = self.base_dir / kind / f"{datetime.now(UTC):%Y-%m-%d}.jsonl"
        try:  # called from except blocks and background loops: a full disk must not kill them
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("ab") as handle:
                handle.write(line.encode("utf-8") + b"\n")
        except OSError as exc:
            print(f"log write failed ({exc}): {line}", file=sys.stderr)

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
