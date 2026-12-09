from datetime import UTC, datetime, timedelta
import unittest

from panoptibot.commands.health import format_health
from panoptibot.commands.privacy import opt_status_line

NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


class HealthFormatTest(unittest.TestCase):
    def test_healthy(self) -> None:
        text = format_health(
            now=NOW, db_ms=3.2, qdrant_ok=True,
            beats={"bot": (NOW - timedelta(seconds=30), {}), "reconciler": (NOW - timedelta(minutes=5), {})},
            channels=[("general", True, 1200), ("art", False, 40)], gate="wait_notice", errors_1h=0,
        )
        self.assertIn("postgres: ok (3.2 ms)", text)
        self.assertIn("qdrant: ok", text)
        self.assertIn("bot heartbeat: 30s ago", text)
        self.assertIn("#general: 1200 messages, backfill done", text)
        self.assertIn("#art: 40 messages, backfilling", text)
        self.assertIn("gate: wait_notice", text)

    def test_database_down(self) -> None:
        text = format_health(now=NOW, db_ms=None, qdrant_ok=False, beats={}, channels=[], gate="unknown", errors_1h=7)
        self.assertIn("postgres: DOWN", text)
        self.assertIn("qdrant: DOWN", text)
        self.assertIn("errors (1h): 7", text)


class PrivacyTest(unittest.TestCase):
    def test_status_lines(self) -> None:
        self.assertIn("collected", opt_status_line(None))
        self.assertIn("opted out", opt_status_line(NOW))


if __name__ == "__main__":
    unittest.main()
