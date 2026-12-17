import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock
import unittest

from panoptibot.commands import health as health_mod
from panoptibot.commands import corrections as corrections_mod
from panoptibot.commands import privacy as privacy_mod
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
        self.assertIn("backfill: 1/2 channels done", text)
        self.assertIn("analysis heartbeat: never", text)
        self.assertNotIn("vector purge queue", text)

    def test_analysis_lines(self) -> None:
        text = format_health(
            now=NOW, db_ms=3.2, qdrant_ok=True, beats={"analysis": (NOW - timedelta(hours=5), {})},
            channels=[], gate="open", errors_1h=0, purge_pending=12,
        )
        self.assertIn("analysis heartbeat: 5h ago", text)
        self.assertIn("vector purge queue: 12", text)

    def test_database_down(self) -> None:
        text = format_health(now=NOW, db_ms=None, qdrant_ok=False, beats={}, channels=[], gate="unknown", errors_1h=7)
        self.assertIn("postgres: DOWN", text)
        self.assertIn("qdrant: DOWN", text)
        self.assertIn("errors (1h): 7", text)


class PrivacyTest(unittest.TestCase):
    def test_status_lines(self) -> None:
        self.assertIn("collected", opt_status_line(None))
        self.assertIn("opted out", opt_status_line(NOW))


class FakeInteraction:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.user = SimpleNamespace(id=1)
        self.sent: list[str] = []
        self.response = SimpleNamespace(defer=self._defer, send_message=self._send)
        self.followup = SimpleNamespace(send=self._follow)

    async def _defer(self, **kwargs: object) -> None:
        self.events.append("defer")

    async def _send(self, content: str, **kwargs: object) -> None:
        self.events.append("send_message")

    async def _follow(self, content: str, **kwargs: object) -> None:
        self.events.append("followup")
        self.sent.append(content)


class FailingDb:
    def __init__(self, events: list[str], ping_ms: float | None = None) -> None:
        self.events, self.ping_ms = events, ping_ms

    async def ping(self) -> float | None:
        return self.ping_ms

    def connection(self) -> object:
        self.events.append("db")
        raise ConnectionError("db down")


class FakeLogger:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, event: str, payload: dict[str, object]) -> None:
        self.errors.append(event)

    def errors_last_hour(self) -> int:
        return 0


def _services(db: FailingDb) -> SimpleNamespace:
    return SimpleNamespace(
        db=db, logger=FakeLogger(), settings=SimpleNamespace(qdrant_url="", qdrant_api_key=""),
        rate_limiter=None, scope=SimpleNamespace(version=1, approved=False, notice_days=7),
    )


class HandlerTest(unittest.TestCase):
    def test_health_replies_when_db_fails_after_ping(self) -> None:
        events: list[str] = []
        services = _services(FailingDb(events, ping_ms=1.0))
        captured = {}
        tree = SimpleNamespace(command=lambda **kw: lambda f: captured.update(fn=f) or f)
        health_mod.register(tree, services)  # type: ignore[arg-type]
        interaction = FakeInteraction(events)
        with mock.patch.object(health_mod, "enforce_command_access", mock.AsyncMock(return_value=True)), \
                mock.patch.object(health_mod, "_qdrant_ok", return_value=True):
            asyncio.run(captured["fn"](interaction))
        self.assertEqual(events[-1], "followup")
        self.assertIn("gate: unknown", interaction.sent[0])
        self.assertTrue(services.logger.errors)

    def test_privacy_show_defers_before_db_and_replies_when_db_down(self) -> None:
        events: list[str] = []
        services = _services(FailingDb(events))
        captured: dict[str, object] = {}
        group = mock.MagicMock()
        group.command = lambda **kw: lambda f: captured.__setitem__(kw["name"], f) or f
        with mock.patch.object(privacy_mod.app_commands, "Group", return_value=group), \
                mock.patch.object(privacy_mod, "render_policy", return_value="policy"):
            privacy_mod.register(mock.MagicMock(), services)  # type: ignore[arg-type]
            interaction = FakeInteraction(events)
            with mock.patch.object(privacy_mod, "enforce_user_command_access", mock.AsyncMock(return_value=True)):
                asyncio.run(captured["show"](interaction))  # type: ignore[operator]
        self.assertEqual(events, ["defer", "db", "followup"])
        self.assertIn("database down", interaction.sent[0])
        self.assertTrue(services.logger.errors)

    def _corrections(self, db) -> tuple[dict, list[str], SimpleNamespace]:
        events: list[str] = []
        services = _services(db(events))
        captured: dict[str, object] = {}
        group = mock.MagicMock()
        group.command = lambda **kw: lambda f: captured.__setitem__(kw["name"], f) or f
        with mock.patch.object(corrections_mod.app_commands, "Group", return_value=group):
            corrections_mod.register(mock.MagicMock(), services)  # type: ignore[arg-type]
        return captured, events, services

    def test_corrections_reply_when_db_down_and_refuse_bad_input(self) -> None:
        captured, events, services = self._corrections(FailingDb)
        interaction = FakeInteraction(events)
        with mock.patch.object(corrections_mod, "enforce_command_access", mock.AsyncMock(return_value=True)):
            asyncio.run(captured["list"](interaction))  # type: ignore[operator]
        self.assertEqual(events, ["defer", "db", "followup"])
        self.assertIn("not available", interaction.sent[0])

        class NoDb(FailingDb):
            @contextlib.asynccontextmanager
            async def connection(self):  # type: ignore[override]
                yield None
        captured, events, services = self._corrections(NoDb)
        interaction = FakeInteraction(events)
        with mock.patch.object(corrections_mod, "enforce_command_access", mock.AsyncMock(return_value=True)):
            asyncio.run(captured["merge"](interaction, "hello", "123456789012345678"))  # type: ignore[operator]
        self.assertIn("Not applied: not a message id", interaction.sent[0])
        self.assertFalse(services.logger.errors)


if __name__ == "__main__":
    unittest.main()
