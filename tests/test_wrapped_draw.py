"""The individual Wrapped renderer on synthetic rows (skipped where Pillow is not installed)."""
import unittest

try:
    from PIL import Image
    from panoptibot.wrapped import draw as D
except ImportError:          # the bot host's test environment may not have Pillow
    D = None


class FakeLook:
    texts = {10: "synthetic <@2> said hi <:x:900000000000000001> 😂", 11: "blorptastic indeed"}

    def __init__(self, texts=None):
        self.texts = self.texts if texts is None else texts

    def name(self, member_id):
        return {1: "Member A", 2: "Member B", 3: "Member C"}.get(member_id, "someone")

    def text(self, message_id):
        return self.texts.get(message_id)

    def emoji(self, emoji_id, animated):
        return Image.new("RGBA", (32, 32), (200, 100, 0, 255))

    def sticker(self, sticker_id):
        return Image.new("RGBA", (64, 64), (0, 100, 200, 255))


def row(period="month", quiet=False):
    days = {"week": 7, "month": 31, "year": 365}[period]
    start = {"week": "2026-12-21", "month": "2026-12-01", "year": "2026-01-01"}[period]
    end = {"week": "2026-12-28", "month": "2027-01-01", "year": "2027-01-01"}[period]
    r = {"v": 1, "period": period, "start": start, "end": end, "tz": "Asia/Seoul", "member": 1, "quiet": quiet,
         "numbers": {"messages": 120, "active_days": 5, "days": days, "busiest_day": start, "busiest_day_messages": 40},
         "usual": {"ratio": 1.5}, "hours": [h % 5 for h in range(24)]}
    if not quiet:
        r |= {"days": [i % 4 for i in range(days)] if period != "week" else None,
              "emoji": [{"id": 900000000000000001, "animated": False, "count": 9}], "sticker": {"id": 5, "count": 2},
              "answered": {"member": 2, "count": 7}, "answered_by": {"member": 3, "count": 6},
              "top_message": {"message": 10, "people": 4},
              "expressions": [{"message": 11, "start": 0, "end": 11, "uses": 30}],
              "distinction": {"title": "Night watch", "caption": "a synthetic caption"},
              "first_message": {"message": 11}, "longest_wait": {"minutes": 95}}
    return r


@unittest.skipIf(D is None, "Pillow not installed")
class RenderTest(unittest.TestCase):
    def test_every_theme_renders_full_and_quiet_rows(self):
        for p in D.PALETTES:
            for m in D.MODES:
                full = D.render(row(), p, m, FakeLook())
                quiet = D.render(row(quiet=True), p, m, FakeLook())
                self.assertEqual(full.width, D.WIDTH)
                self.assertEqual(quiet.width, D.WIDTH)
                self.assertGreater(full.height, quiet.height)

    def test_every_period_renders(self):
        heights = {p: D.render(row(p), look=FakeLook()).height for p in ("week", "month", "year")}
        self.assertTrue(all(h > 800 for h in heights.values()))

    def test_missing_text_skips_quote_blocks(self):
        with_text = D.render(row(), look=FakeLook()).height
        without = D.render(row(), look=FakeLook(texts={})).height
        self.assertLess(without, with_text)

    def test_missing_blocks_are_skipped(self):
        r = row()
        bare = {k: r[k] for k in ("v", "period", "start", "end", "member", "quiet")}
        self.assertLess(D.render(bare).height, D.render(r, look=FakeLook()).height)

    def test_quote_tokens(self):
        toks = D.quote_tokens(FakeLook.texts[10], FakeLook())
        text = "".join(t for t in toks if isinstance(t, str))
        self.assertIn("@Member B", text)
        self.assertNotIn("<@2>", text)
        self.assertNotIn("😂", text)
        self.assertNotIn("<:x:", text)
        self.assertEqual(sum(not isinstance(t, str) for t in toks), 1)
        long = D.quote_tokens("x" * 500, FakeLook())
        self.assertEqual(len(long[0]), D.QUOTE_MAX + 1)
        self.assertTrue(long[0].endswith("…"))

    def test_unknown_theme(self):
        with self.assertRaises(ValueError):
            D.theme("teal", "dark")


if __name__ == "__main__":
    unittest.main()
