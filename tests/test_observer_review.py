"""Review infrastructure on synthetic data: report notes and their pruning, what is shown first, and the cues that
point a reviewer at claims the verifier cannot check. Nothing here is a real label."""
import os
import stat
import tempfile
import unittest
from pathlib import Path

from panoptibot.observer import render as RD
from panoptibot.observer import review as RV


class ReportNotesTest(unittest.TestCase):
    def test_store_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            out = RV.store(root, {"page": "lore", "lore": {"zorbo": {"reading": "the_servers_own"},
                                                           "blorp": {"note": "x"}}, "junk": {"a": 1}}, "tester")
            self.assertEqual((out["entries"], out["lore"]), (1, 2))
            self.assertNotIn("junk", RV.load(root, "lore")[0])
            self.assertEqual(stat.S_IMODE(os.stat(root / "review_notes" / "lore.json").st_mode), 0o600)
            self.assertEqual(RV.prune(root, "lore", {"zorbo"}), 1)        # blorp is no longer in use anywhere
            self.assertEqual(list(RV.load(root, "lore")[0]["lore"]), ["zorbo"])
            with self.assertRaises(ValueError):
                RV.store(root, {"page": "nope"}, "tester")


class PriorityTest(unittest.TestCase):
    def cand(self, key, **kw):
        c = {"key": key, "kind": "incident", "values": {"title": key, "messages": 20}, "method": "", "lines": [],
             "score": 0.0, "selected": False, "why_not": ""}
        c.update(kw)
        return c

    def test_screen_priority_prefers_disagreement_then_judgement_calls(self) -> None:
        clear = self.cand("a", screen={"categories": ["health"]})
        mild = self.cand("b", screen={"categories": ["humiliation"]})
        split = self.cand("c", screen={"categories": ["health"]}, screen_repeats=[True, False])
        order = sorted([clear, mild, split], key=lambda c: -RD.screen_priority(c)[0])
        self.assertEqual([c["key"] for c in order], ["c", "b", "a"])
        self.assertIn("second screening", RD.screen_priority(split)[1][0])

    def test_near_misses_are_publishable_and_liked_or_cut_by_a_budget(self) -> None:
        issue = {"candidates": [
            self.cand("liked", score=0.6, read={"entertainment": 2}),
            self.cand("dull", score=0.7, read={"entertainment": 0}),
            self.cand("hidden", score=0.9, why_not="sensitive: health"),
            dict(self.cand("fact", score=0.5, why_not="the issue already has enough of this"), kind="pairs"),
            self.cand("chosen", score=0.9, selected=True, read={"entertainment": 3})]}
        self.assertEqual([c["key"] for c in RD.near_misses(issue)], ["liked", "fact"])

    def test_cues_ignore_quotations(self) -> None:
        self.assertEqual(RD.cues('Nobody replied, because "everyone left"'),
                         ["superlative or total", "cause or sequence", "who did what to whom"])
        self.assertEqual(RD.cues('They said "nobody ever won"'), [])


class LoreFirstTest(unittest.TestCase):
    def test_groups_of_disagreement(self) -> None:
        from types import SimpleNamespace as N
        from panoptibot.observer import lore_report as LR
        lives = [N(term=t) for t in ("slangy", "fresh", "gamename", "ours", "plain")]
        known = {"slangy": "internet_slang_or_meme", "fresh": "unknown_to_me", "gamename":
                 "name_of_media_product_person_or_place", "ours": "unknown_to_me", "plain": "general_word"}
        origins = {"slangy": {"label": "one or two first users, spread later"},
                   "fresh": {"label": "arrived with 5 people within 14 days"},
                   "gamename": {"label": "arrived with 6 people within 14 days"},
                   "ours": {"label": "one or two first users, spread later"},
                   "plain": {"label": "arrived with 4 people within 14 days"}}
        got = [(l.term, why.split(",")[0].split(":")[0]) for l, why in LR.review_first(lives, known, origins)]
        self.assertEqual([t for t, _ in got], ["slangy", "fresh", "gamename", "ours"])   # plain is uncontroversial
        self.assertEqual(LR.review_first(lives, {}, origins), [])                        # needs the model's reading


if __name__ == "__main__":
    unittest.main()


class BundleTest(unittest.TestCase):
    def test_one_document_with_every_page_and_unique_radio_names(self) -> None:
        from panoptibot.observer import bundle as BD
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "observer"
            for w in ("2026-W10", "2026-W11"):
                (root / w).mkdir(parents=True)
                (root / w / "issue.json").write_text("{}")
                (root / w / "review.html").write_text(
                    f'<html><head><style>{RD.CSS}</style></head><body data-week="{w}"><div class="savebar">x <a href="../index.html">index</a></div>'
                    '<fieldset data-item="k" data-kind="sections"><input type="radio" name="v0" data-f="verdict" '
                    'value="keep"></fieldset><img src="data:image/png;base64,AAAA"><script>alert(1)</script></body></html>')
            (root / "lore.html").write_text(f'<html><style>{RD.CSS}</style><body data-page="lore">lore page</body></html>')
            (root.parent / "audit_probe").mkdir()
            (root.parent / "audit_probe" / "cases.html").write_text("<!doctype html><style>.m{padding:2px}</style><h1>cases</h1>")
            page = BD.build(root)
        self.assertEqual(page.count('<section class="page"'), 4)
        self.assertIn('name="w-2026-W10-v0"', page)
        self.assertIn('name="w-2026-W11-v0"', page)
        self.assertNotIn("alert(1)", page)                   # page scripts are replaced by the document's own
        self.assertIn('data-week="2026-W10"', page)
        self.assertIn("#a-audit .m{", page)                  # the cases page's style stays inside its section
        self.assertNotIn('href="../', page)                  # no links that need other files

    def test_blind_style_comparison_and_its_place_in_the_bundle(self) -> None:
        import json
        from panoptibot.observer import bundle as BD
        from panoptibot.observer import compare as CP
        def issue(head, body):
            return {"week": "2026-W10", "range": "r", "ledger": {}, "candidates": [
                {"key": "conv:1", "kind": "incident", "selected": True, "values": {"title": "t"}, "lines": [],
                 "method": "m"}], "text": {"headline": head, "closing": "", "sections": [
                {"item": "conv:1", "heading": "", "body": body, "ok": True}]}}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "observer"
            for store, head, meta in ((root / "baselines" / CP.ORIGINAL, "first", None),
                                      (root / "variants" / "style-a", "second", {"compare": True, "description": "A"}),
                                      (root / "variants" / "other", "third", None)):
                (store / "2026-W10").mkdir(parents=True)
                (store / "2026-W10" / "issue.json").write_text(json.dumps(issue(head, head + " body")))
                (store / "2026-W10" / "review.html").write_text(f'<body data-week="2026-W10">{head} page</body>')
                if meta:
                    (store / "variant.json").write_text(json.dumps(meta))
            page = CP.html(root)
            self.assertIn("first body", page)
            self.assertIn("second body", page)
            self.assertNotIn("third", page)                    # not marked for comparison
            self.assertIn('data-item="2026-W10:style-a"', page)
            self.assertIn("version B", page)
            (root / "style_compare.html").write_text(page)
            whole = BD.build(root)
        self.assertIn('id="s-style"', whole)
        self.assertNotIn("v-style-a-", whole)                  # shown on the comparison page instead
        self.assertIn("v-other-2026-W10", whole)


class CardsTest(unittest.TestCase):
    def test_labels_are_short_only_when_unambiguous(self) -> None:
        from panoptibot.observer import cards as CD
        lab = CD.labels(["Sam Lee", "sam_k", "Rowan T", "Al B", "★Mina★"])
        self.assertEqual(lab["Sam Lee"], "Sam Lee")          # two names start with sam
        self.assertEqual(lab["sam_k"], "sam_k")
        self.assertEqual(lab["Rowan T"], "Rowan")
        self.assertEqual(lab["Al B"], "Al B")                # too short to stand alone
        self.assertEqual(lab["★Mina★"], "Mina")

    def test_discord_messages_keep_cards_whole_and_skip_failed(self) -> None:
        from panoptibot.observer import cards as CD
        line = {"id": 1, "author": "Rowan T", "label": "Rowan", "text": "synthetic " * 20}
        cards = [{"type": "exchange", "text": "", "lines": [line] * 6, "ok": True, "generated": False}] * 3
        cards.append({"type": "observation", "text": "failed one", "lines": [], "ok": False, "generated": True})
        msgs = CD.discord_messages("h", cards)
        self.assertTrue(all(len(m) <= 2000 for m in msgs) and len(msgs) >= 2)
        self.assertTrue(all("> **Rowan:**" in m for m in msgs[1:]))
        self.assertNotIn("failed one", "".join(msgs))
        self.assertEqual(CD.generated_words(cards), 0)


class BuildGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_week_that_has_not_ended_is_refused(self) -> None:
        from datetime import UTC, datetime, timedelta
        from pathlib import Path
        from zoneinfo import ZoneInfo
        from panoptibot.observer import issue as OI
        label = (datetime.now(UTC) + timedelta(days=3)).strftime("%G-W%V")
        with self.assertRaises(ValueError):
            await OI.build(None, None, label, ZoneInfo("Asia/Seoul"), Path("/nonexistent"))


class CutOffTest(unittest.TestCase):
    def test_a_paragraph_ending_where_a_quotation_began_fails(self) -> None:
        from panoptibot.observer import writer as W
        item = {"values": {}, "lines": ["a: synthetic line here"]}
        cut = "Someone asked a perfectly reasonable question about the fridge and got answered with"
        self.assertIn("looks cut off (no closing punctuation)", W.verify(cut, item, []))
        whole = cut + " \u201csynthetic line here\u201d"
        self.assertNotIn("looks cut off (no closing punctuation)", W.verify(whole, item, []))
