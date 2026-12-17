from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock
import contextlib
import io
import tempfile
import unittest

from panoptibot.ops.watchdog import evaluate, format_alert, transitions
from scripts import watchdog as script

NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def beats(bot_age: timedelta, rec_age: timedelta, errors: int = 0) -> dict:
    return {"bot": (NOW - bot_age, {"errors_1h": errors}), "reconciler": (NOW - rec_age, {})}


def failing(checks: list) -> set[str]:
    return {c.name for c in checks if c.failing}


class EvaluateTest(unittest.TestCase):
    def test_healthy(self) -> None:
        self.assertEqual(failing(evaluate(NOW, beats(timedelta(minutes=1), timedelta(minutes=30)))), set())

    def test_stale_bot_reconciler_and_errors(self) -> None:
        checks = evaluate(NOW, beats(timedelta(minutes=16), timedelta(hours=3), errors=21))
        self.assertEqual(failing(checks), {"bot", "reconciler", "errors"})

    def test_analysis_checked_only_once_it_has_beaten(self) -> None:
        healthy = beats(timedelta(minutes=1), timedelta(minutes=1))
        self.assertNotIn("analysis", {c.name for c in evaluate(NOW, healthy)})
        fresh = {**healthy, "analysis": (NOW - timedelta(hours=25), {})}
        self.assertEqual(failing(evaluate(NOW, fresh)), set())
        stale = {**healthy, "analysis": (NOW - timedelta(hours=27), {})}
        self.assertEqual(failing(evaluate(NOW, stale)), {"analysis"})

    def test_missing_beats_fail(self) -> None:
        self.assertEqual(failing(evaluate(NOW, {})), {"bot", "reconciler"})

    def test_database_unreachable_reports_only_database(self) -> None:
        checks = evaluate(NOW, None)
        self.assertEqual([(c.name, c.failing) for c in checks], [("database", True)])


class TransitionsTest(unittest.TestCase):
    def test_alert_once_then_recover(self) -> None:
        down = evaluate(NOW, beats(timedelta(hours=1), timedelta(minutes=1)))
        new, recovered, state = transitions(down, set())
        self.assertEqual([c.name for c in new], ["bot"])
        new, recovered, state = transitions(down, state)
        self.assertEqual((new, recovered), ([], []))
        up = evaluate(NOW, beats(timedelta(minutes=1), timedelta(minutes=1)))
        new, recovered, state = transitions(up, state)
        self.assertEqual([c.name for c in recovered], ["bot"])
        self.assertEqual(state, set())

    def test_unknown_checks_keep_their_state_while_db_is_unreachable(self) -> None:
        _, recovered, state = transitions(evaluate(NOW, None), {"bot"})
        self.assertEqual(recovered, [])
        self.assertEqual(state, {"bot", "database"})

    def test_format_alert(self) -> None:
        down = evaluate(NOW, beats(timedelta(hours=1), timedelta(minutes=1)))
        text = format_alert(*transitions(down, set())[:2])
        self.assertIn("Problem:", text)
        self.assertIn("bot", text)
        self.assertTrue(text.isascii())
        self.assertNotIn("*", text)
        up = evaluate(NOW, beats(timedelta(minutes=1), timedelta(minutes=1)))
        self.assertTrue(format_alert(*transitions(up, {"bot"})[:2]).startswith("Recovered:"))
        self.assertIsNone(format_alert([], []))


class StateTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.json"

    def test_corrupt_file_loads_as_empty(self) -> None:
        self.path.write_text("{not json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(script.load_state(self.path), set())
        self.assertIn("unreadable", out.getvalue())

    def test_missing_file_loads_as_empty(self) -> None:
        self.assertEqual(script.load_state(self.path), set())

    def test_round_trip_leaves_no_temp_files(self) -> None:
        script.save_state(self.path, {"bot", "database"})
        self.assertEqual(script.load_state(self.path), {"bot", "database"})
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["state.json"])

    def test_failed_webhook_leaves_state_unchanged(self) -> None:
        script.save_state(self.path, {"bot"})
        env = {"WATCHDOG_STATE_PATH": str(self.path), "WATCHDOG_DATABASE_URL": "x",
               "WATCHDOG_WEBHOOK_URL": "x", "WATCHDOG_ENV_FILE": "/nonexistent"}
        with (
            mock.patch.dict("os.environ", env),
            mock.patch.object(script, "_read", mock.AsyncMock(return_value=None)),
            mock.patch.object(script, "post_webhook", side_effect=OSError("down")),
            self.assertRaises(OSError),
        ):
            script.main()
        self.assertEqual(script.load_state(self.path), {"bot"})


if __name__ == "__main__":
    unittest.main()
