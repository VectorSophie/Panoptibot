"""Individual Wrapped rows on a small invented history (synthetic: members 1 to 4, made-up text)."""
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from panoptibot.observer import facts as F
from panoptibot.wrapped import build as B

TZ = ZoneInfo("Asia/Seoul")


def history():
    msgs, reactions, mid = [], {}, 1000
    t = datetime(2026, 11, 2, 9, tzinfo=TZ)           # Monday
    while t < datetime(2026, 12, 7, tzinfo=TZ):
        for a in (1, 2, 3):
            mid += 1
            text = "hello there <:wave:900000000000000001>" if a == 1 else "fine thanks"
            msgs.append(F.Msg(mid, a, 10, t, mid - 1 if a == 2 else None, text, False))
        if t.date() == date(2026, 11, 26):
            mid += 1
            msgs.append(F.Msg(mid, 4, 10, t + timedelta(minutes=1), None, "quiet one", False))
        t += timedelta(hours=2)
    reactions[1001] = [(2, "x"), (3, "y"), (4, "z")]
    return F.History(TZ, msgs, {1: "Member A", 2: "Member B", 3: "Member C", 4: "Member D"}, {10: ("c", None)},
                     reactions)


class BuildTest(unittest.TestCase):
    def test_periods(self):
        now = datetime(2026, 12, 31, 21, tzinfo=TZ)
        self.assertEqual(B.latest("week", now, TZ), (date(2026, 12, 21), date(2026, 12, 28)))
        self.assertEqual(B.latest("month", now, TZ), (date(2026, 11, 1), date(2026, 12, 1)))
        self.assertEqual(B.latest("year", now, TZ), (date(2025, 1, 1), date(2026, 1, 1)))
        self.assertEqual(B.latest("year", datetime(2027, 1, 1, 0, 5, tzinfo=TZ), TZ), (date(2026, 1, 1), date(2027, 1, 1)))

    def test_rows_and_screen(self):
        h = history()
        rows, cands = B.build(h, {}, "month", date(2026, 11, 1), date(2026, 12, 1))
        by = {r["member"]: r for r in rows}
        self.assertEqual(set(by), {1, 2, 3, 4})
        self.assertTrue(by[4]["quiet"])
        self.assertNotIn("emoji", by[4])
        self.assertEqual(sum(by[1]["hours"]), by[1]["numbers"]["messages"])
        self.assertEqual(len(by[1]["days"]), 30)
        self.assertEqual(by[1]["emoji"][0]["id"], 900000000000000001)
        self.assertEqual(by[2]["answered"]["member"], 1)
        self.assertEqual(by[1]["answered_by"]["member"], 2)
        self.assertEqual(by[1]["top_message"]["message"], 1001)
        self.assertEqual(by[1]["usual"], None)          # no earlier month in the archive
        key = by[1]["top_message"]["_cand"]
        for c in cands:
            c.screen = {"publishable": c.key != key, "unsafe_ids": []}
        out = {r["member"]: r for r in B.apply(rows, cands, h)}
        self.assertIsNone(out[1]["top_message"])
        self.assertNotIn("_cand", str(out))

    def test_unscreened_quotes_are_dropped(self):
        h = history()
        rows, cands = B.build(h, {}, "month", date(2026, 11, 1), date(2026, 12, 1))
        self.assertTrue(cands)
        out = B.apply(rows, cands, h)
        self.assertFalse(any(r.get("top_message") or r.get("first_message") for r in out))


if __name__ == "__main__":
    unittest.main()
