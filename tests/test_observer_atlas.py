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


if __name__ == "__main__":
    unittest.main()
