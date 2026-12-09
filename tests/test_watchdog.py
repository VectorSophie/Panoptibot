from datetime import UTC, datetime, timedelta
import unittest

from panoptibot.ops.watchdog import evaluate, format_alert, transitions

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
        self.assertIn("bot", text)
        self.assertIsNone(format_alert([], []))


if __name__ == "__main__":
    unittest.main()
