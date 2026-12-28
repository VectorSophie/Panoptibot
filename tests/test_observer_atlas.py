"""Culture Atlas on a synthetic history: the reply and mention network, sessions, reach, distinct words."""
import unittest
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from panoptibot.observer import atlas as AT
from panoptibot.observer import facts as F

T0 = datetime(2026, 3, 2, 12, tzinfo=UTC)


def history():
    msgs, mid = [], 1
    for day in range(30):
        for k, (author, text) in enumerate([(1, "morning all"), (2, "hello there"), (3, "hi"), (1, "zorbo zorbo"),
                                            (2, "nice weather"), (3, "agreed")]):
            reply = mid - 1 if k in (1, 2) else None
            msgs.append(F.Msg(mid, author, 7, T0 + timedelta(days=day, minutes=k), reply,
                              text + (" zorbo" if author == 1 else ""), False, (3,) if k == 4 else ()))
            mid += 1
    return F.History(ZoneInfo("UTC"), msgs, {1: "ann", 2: "ben", 3: "cyd"}, {7: ("general", None)},
                     {1: [(2, "A"), (3, "A")]})


class AtlasTest(unittest.TestCase):
    def test_network_people_and_distinct_words(self) -> None:
        h = history()
        net = AT.network(h)
        self.assertEqual(net["2026-03"][(2, 1)], 30.0)          # ben replies to ann every day
        self.assertEqual(net["2026-03"][(2, 3)], 15.0)          # and mentions cyd (0.5 each)
        ppl = {p.name: p for p in AT.people(h, AT.by_author_terms(h))}
        self.assertEqual(ppl["ann"].sessions_started, 30)       # first message of each day, after a long silence
        self.assertEqual(ppl["ben"].reach, 1)
        self.assertEqual(ppl["ann"].reactions_received, 2)
        self.assertTrue(all(p.small_sample for p in ppl.values()))
        words = AT.distinct({1: __import__("collections").Counter({"zorbo": 90, "hi": 10, "the": 400}),
                             2: __import__("collections").Counter({"hi": 50, "the": 450}),
                             3: __import__("collections").Counter({"hi": 60, "the": 440})})
        self.assertEqual(words[1][0][0], "zorbo")
        page, counts = AT.report(h)
        self.assertIn("How the server talks to itself", page)
        self.assertEqual(counts["members"], 3)

    def test_lift_normalises_by_activity(self) -> None:
        from collections import Counter
        # ann sends a lot to everyone; ben's few messages all go to cyd, who receives little otherwise
        edges = Counter({(1, 2): 40, (1, 3): 40, (2, 3): 10, (3, 1): 10})
        x = AT.lift(edges)
        self.assertGreater(x[(2, 3)], x[(1, 2)])                # ben to cyd is stronger than its raw 10 suggests
        self.assertAlmostEqual(x[(1, 2)], 40 / (80 * 40 / 100))

    def test_change_against_own_baseline(self) -> None:
        msgs, mid = [], 1
        for mo, n in enumerate([60, 70, 65, 75, 68, 300], start=1):   # five ordinary months, then a burst
            for k in range(n):
                msgs.append(F.Msg(mid, 1, 7, datetime(2026, mo, 1 + k % 28, k % 24, tzinfo=UTC), None, "x", False, ()))
                mid += 1
        h = F.History(ZoneInfo("UTC"), msgs, {1: "ann"}, {7: ("general", None)}, {})
        changes = AT.baseline_changes(h)
        self.assertEqual([(c["month"], c["metric"]) for c in changes if c["metric"] == "messages"], [("2026-06", "messages")])
        self.assertEqual(changes[0]["baseline_months"], 5)
        self.assertFalse([c for c in changes if c["metric"] == "reply_share"])    # always 0: no spread, no claim
        self.assertFalse(AT.baseline_changes(h, upto="2026-05"))

if __name__ == "__main__":
    unittest.main()
