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

    def test_discovery_marks(self) -> None:
        with tempfile.TemporaryDirectory() as d:          # the bundle saves the discoveries page under kind "discovery"
            root = Path(d)
            out = RV.store(root, {"page": "discoveries", "discovery": {"callback:1": {"verdict": "interesting"},
                                                                       "ritual:x": {"verdict": "obvious"}}}, "tester")
            self.assertEqual(out["discovery"], 2)
            self.assertEqual(RV.prune(root, "discoveries", {"callback:1"}), 1)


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


class CaptionTest(unittest.TestCase):
    """Synthetic facts, one per identity the facts module can produce."""
    LINE = [{"id": 1, "author": "Sam Lee", "label": "Sam", "text": "synthetic line"}]
    FACTS = {
        ("volume", "volume"): {"messages": 6703, "people_active": 31, "median_8_weeks": 5400},
        ("clock", "clock"): {"busiest_hour": "23:00", "longest_silence_hours": 7.5, "silence_from": "Tuesday 04:10",
                             "silence_to": "Tuesday 11:40"},
        ("channel_revived:9", "channel"): {"channel": "synthetic-channel", "messages": 44, "quiet_days_before": 30},
        ("night_owl", "award"): {"person": "Sam Lee", "messages_02_to_05": 61},
        ("newcomer:5", "people"): {"person": "Sam Lee"},
        ("return:5", "people"): {"person": "Sam Lee", "days_away": 150},
        ("surge:5", "people"): {"person": "Sam Lee", "messages": 412, "usual_weekly_median": 90, "ratio": 4.6},
        ("reacted:7", "reactions"): {"person": "Sam Lee", "reactors": 6, "channel": "c"},
        ("reaction_emoji", "reactions"): {"emoji": "x", "uses": 40, "reactions_total": 300},
        ("pair:5:6", "pairs"): {"people": ["Sam Lee", "Rowan T"], "replies_between_them": 38,
                                "explicit_replies_total": 400},
        ("first_reply:5:6", "pairs"): {"people": ["Sam Lee", "Rowan T"]},
        ("milestone:400000", "milestone"): {"nth_message": 400000, "person": "Sam Lee", "channel": "c"},
        ("milestone:5:3000", "milestone"): {"person": "Sam Lee", "nth_message_of_theirs": 3000},
        ("term:blorp", "lore_new"): {"term": "blorp", "uses_this_week": 12, "people_this_week": 4,
                                     "expected_uses": 0.0, "weeks_silent_before": 0},
        ("term:blorp", "lore_revived"): {"term": "blorp", "uses_this_week": 9, "people_this_week": 3,
                                         "expected_uses": 0.2, "weeks_silent_before": 14},
        ("term:blorp", "lore"): {"term": "blorp", "uses_this_week": 30, "people_this_week": 5, "expected_uses": 4.4,
                                 "weeks_silent_before": 0},
        ("term:blorp", "topic"): {"term": "blorp", "uses_this_week": 30, "people_this_week": 5,
                                  "expected_uses": 0.3, "weeks_silent_before": 0},
        ("lore_age:blorp:52", "lore_history"): {"term": "blorp", "first_observed": "2025-12-01",
                                                "weeks_since_first": 52, "uses_ever": 1204, "people_ever": 17,
                                                "peak_week": "2026-03-02", "peak_week_uses": 88},
        ("lore_people:blorp:10", "lore_history"): {"term": "blorp", "first_observed": "2025-12-01",
                                                   "people_ever": 10},
        ("year_ago", "year_ago"): {"week_of": "2025-12-22", "messages_then": 3100, "people_then": 22},
    }
    NO_CAPTION = {"reaction_emoji"}       # a custom emoji would show as its code; skipped on purpose

    def captions(self):
        from panoptibot.observer import cards as CD
        return {k: CD.caption({"key": k[0], "kind": k[1], "values": v}, self.LINE) for k, v in self.FACTS.items()}

    def test_a_return_is_not_a_first_message(self) -> None:
        got = self.captions()
        self.assertEqual(got[("return:5", "people")]["text"], "First message from Sam Lee in 150 days.")
        self.assertEqual(got[("newcomer:5", "people")]["text"], "First message from Sam Lee.")
        self.assertNotIn("first", got[("surge:5", "people")]["text"].lower())
        self.assertNotIn("first", got[("pair:5:6", "pairs")]["text"].lower())

    def test_every_number_comes_from_the_values(self) -> None:
        import re
        for (key, kind), cap in self.captions().items():
            if cap is None:
                continue
            values = " ".join(str(x) for x in self.FACTS[(key, kind)].values()) + " 02:00 05:00"   # method's hours
            for n in re.findall(r"\d[\d,]*(?:\.\d+)?", cap["text"]):
                self.assertIn(n.replace(",", ""), values.replace(",", ""), f"{key} {kind}: {n}")

    def test_every_fact_identity_has_a_caption_or_a_reason(self) -> None:
        import re
        src = (Path(__file__).parent.parent / "panoptibot/observer/facts.py").read_text()
        idents = set(re.findall(r'Fact\(f?"([a-z_]+)', src)) | {"lore_age", "lore_people"}
        made = {k.split(":")[0] for k, _ in self.FACTS}
        self.assertEqual(idents - made, set(), "a fact identity without a synthetic case here")
        got = self.captions()
        for (key, kind), cap in got.items():
            if key.split(":")[0] in self.NO_CAPTION:
                self.assertIsNone(cap)
            else:
                self.assertIsNotNone(cap, key)

    def test_year_ago_evidence_stays_in_its_week(self) -> None:
        from datetime import UTC, datetime, timedelta
        from zoneinfo import ZoneInfo
        from panoptibot.observer import facts as F
        from panoptibot.observer import lore as L
        tz = ZoneInfo("Asia/Seoul")
        wk = F.week("2026-W10", tz)
        then = wk.shifted(-52)
        msgs = [F.Msg(1, 1, 1, then.start - timedelta(days=200), None, "blorp", False)]
        msgs += [F.Msg(10 + k, 2 + k % 3, 1, then.start + timedelta(hours=k), None, "blorp", False)
                 for k in range(60)]
        msgs += [F.Msg(100 + k, 2, 1, wk.start + timedelta(hours=k), None, "x", False) for k in range(5)]
        h = F.History(tz, msgs, {1: "A", 2: "B", 3: "C", 4: "D"}, {1: ("c", None)}, {})
        start = lambda at: (at.astimezone(tz) - timedelta(days=at.astimezone(tz).weekday())).date()
        counts = L.count(((m.id, m.author, m.at, m.text) for m in h.msgs), start, frozenset())
        periods = {p: k for k, p in enumerate(counts.periods)}
        fact = F.year_ago(h, wk, counts, lambda w: periods.get(w.start.date()))[0]
        self.assertEqual(fact.values["rising_terms_then"], ["blorp"])     # first used 200 days before
        self.assertNotIn(1, fact.messages)
        self.assertTrue(all(then.start <= h.by_id[i].at < then.end for i in fact.messages))


class ScreenIdsTest(unittest.IsolatedAsyncioTestCase):
    """Synthetic: a fact quoting the middle message of nine; the screen sees all nine and excludes line 5, which is
    the quoted message itself (the numbering bug behind four draft sections until 2026-12-30)."""
    def setUp(self) -> None:
        from datetime import UTC, datetime, timedelta
        from zoneinfo import ZoneInfo
        from panoptibot.observer import facts as F
        t0 = datetime(2026, 3, 2, tzinfo=UTC)
        msgs = [F.Msg(100 + k, 1 + k % 2, 7, t0 + timedelta(minutes=k), None,
                      "secret synthetic line" if k == 4 else f"ordinary synthetic line {k}", False) for k in range(9)]
        self.h = F.History(ZoneInfo("UTC"), msgs, {1: "Sam Lee", 2: "Rowan T"}, {7: ("c", None)}, {})

    async def test_unsafe_numbers_become_the_ids_the_screen_saw(self) -> None:
        from panoptibot.observer import editor as ED
        from panoptibot.observer import facts as F
        from panoptibot.observer import issue as OI
        from panoptibot.observer import writer as W
        fact = F.Fact("reacted:104", "reactions", {"person": "Sam Lee", "reactors": 5, "channel": "c"}, 0.5, "m",
                      people=[1], messages=[104])
        c = ED.from_fact(self.h, fact)
        self.assertEqual([l["n"] for l in c.lines], [1])               # the fact's own numbering

        class Screen:
            async def json(self, prompt, schema, **_):
                n = next(int(x.split("]")[0]) for x in prompt.split("[")[1:] if "secret" in x.split("\n")[0])
                return {"publishable": True, "categories": ["humiliation"], "unsafe_lines": [n], "reason": "synthetic"}
        await ED.screen(Screen(), [c], OI.context_of(self.h))
        self.assertEqual(c.screen["unsafe_lines"], [5])
        self.assertEqual(c.screen["unsafe_ids"], [104])
        self.assertEqual(ED.safe_lines(c), [])
        self.assertEqual(W.item_for_prompt(c.as_dict())["lines"], [])
        stored = {**c.as_dict(), "screen": {k: v for k, v in c.screen.items() if k != "unsafe_ids"}}
        self.assertEqual(ED.safe_lines(stored), [])                     # older stores: a fact loses all its lines

    async def test_read_and_writer_never_see_kept_out_lines_or_generated_titles(self) -> None:
        from panoptibot.observer import editor as ED
        from panoptibot.observer import facts as F
        from panoptibot.observer import writer as W
        inc = F.Incident("conv:1", 1, None, "synthetic title", "synthetic description", "c",
                         [m.id for m in self.h.msgs], [1, 2], F.features(self.h, self.h.msgs, 9), [])
        c = ED.from_incident(self.h, inc)
        secret_n = next(l["n"] for l in c.lines if "secret" in l["text"])
        c.screen = {"publishable": True, "categories": [], "unsafe_lines": [secret_n],
                    "unsafe_ids": [next(l["id"] for l in c.lines if l["n"] == secret_n)], "reason": "synthetic"}
        seen = []

        class Reader:
            async def json(self, prompt, schema, **_):
                seen.append(prompt)
                return {"entertainment": 2, "hook": "synthetic hook", "best_lines": [secret_n]}
        await ED.read(Reader(), [c])
        self.assertNotIn("secret", seen[0])
        self.assertNotIn("synthetic title", seen[0])
        item = W.item_for_prompt(c.as_dict())
        self.assertFalse(any("secret" in l for l in item["lines"]))
        self.assertNotIn("title", item["values"])
        self.assertNotIn("description", item["values"])
