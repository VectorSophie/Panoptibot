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
