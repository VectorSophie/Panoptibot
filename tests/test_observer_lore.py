"""Lore statistics on synthetic chat: tokenising, the informative-prior log-odds, adoption and revival."""
import math
import os
import unittest
from datetime import UTC, datetime, timedelta

from panoptibot.observer import lore as L

T0 = datetime(2026, 1, 5, tzinfo=UTC)


def week_of(at: datetime) -> int:
    return (at - T0).days // 7


def chat(weeks: dict[int, list[tuple[int, str]]]):
    """Synthetic rows: {week: [(author, text), ...]} -> (id, author, at, text) in time order."""
    rows, mid = [], 1
    for w in sorted(weeks):
        for k, (author, text) in enumerate(weeks[w]):
            rows.append((mid, author, T0 + timedelta(days=7 * w, minutes=k), text))
            mid += 1
    return rows


FILLER = [(1, "what are you doing today"), (2, "nothing much just work"), (3, "same here honestly")] * 20


class TermsTest(unittest.TestCase):
    def test_words_pairs_and_emoji_without_links_mentions_or_names(self) -> None:
        ts = L.terms("Bonk <@123> https://x.y/z <:pog:99> \U0001F480 alice SAID bonk", frozenset({"alice"}))
        self.assertEqual(sorted(ts), sorted([":pog:", "\U0001F480", "bonk", "said", "bonk",
                                             "said bonk"]))

    def test_general_rarity_puts_invented_words_below_common_ones(self) -> None:
        self.assertGreater(L.rarity("the"), 1000 * L.rarity("blorptastic"))


class RisingTest(unittest.TestCase):
    def setUp(self) -> None:
        weeks = {w: list(FILLER) for w in range(6)}
        # an invented word adopted by three people in week 5, and a common word used once by everyone in week 5
        weeks[5] += [(1, "blorptastic"), (2, "so blorptastic"), (3, "blorptastic again"), (2, "blorptastic"),
                     (1, "the house"), (2, "the house"), (3, "the house"), (1, "the house")]
        self.c = L.count(chat(weeks), week_of)

    def test_an_adopted_invented_word_rises_and_a_common_word_does_not(self) -> None:
        got = {t.term: t for t in L.rising(self.c, 5)}
        self.assertIn("blorptastic", got)
        self.assertEqual(got["blorptastic"].people, 3)
        self.assertEqual(got["blorptastic"].past, 0)
        self.assertGreater(got["blorptastic"].surprise, got["house"].surprise)
        self.assertGreater(got["blorptastic"].specificity, 3)    # ours
        self.assertLess(got["house"].specificity, 2)             # everyone's word

    def test_compares_only_with_the_past(self) -> None:
        # week 0 has no past at all: nothing can be called rising
        self.assertEqual(L.rising(self.c, 0), [])

    def test_adoption_lists_first_use_per_person_in_order(self) -> None:
        self.assertEqual([a for a, _, _ in L.adoption(self.c, "blorptastic")], [1, 2, 3])
        self.assertEqual(L.series(self.c, "blorptastic"), [0, 0, 0, 0, 0, 4])


class RevivalTest(unittest.TestCase):
    def test_silent_weeks_before_a_return_are_counted(self) -> None:
        weeks = {w: list(FILLER) for w in range(12)}
        weeks[0] += [(1, "zorbo"), (2, "zorbo"), (3, "zorbo"), (1, "zorbo")]
        weeks[11] += [(2, "zorbo"), (3, "zorbo"), (1, "zorbo"), (2, "zorbo")]
        got = {t.term: t for t in L.rising(L.count(chat(weeks), week_of), 11)}
        self.assertEqual(got["zorbo"].weeks_silent, 10)
        self.assertEqual(got["zorbo"].past, 4)


class LifeTest(unittest.TestCase):
    def test_status_peak_revivals_and_asof(self) -> None:
        weeks = {w: list(FILLER) for w in range(40)}
        for w, n in ((2, 3), (3, 6), (4, 2), (20, 4)):
            weeks[w] += [(1 + k % 3, "zorbo") for k in range(n)]
        c = L.count(chat(weeks), week_of)
        now = L.life(c, "zorbo")
        self.assertEqual((now.first_period, now.peak_period, now.peak_uses, now.total, now.people),
                         (2, 3, 6, 15, 3))
        self.assertEqual((now.revivals, now.longest_silence, now.status), (1, 15, "dormant"))
        then = L.life(c, "zorbo", asof=21)         # only what was observable in week 21
        self.assertEqual((then.status, then.total, then.revivals), ("revived", 15, 1))
        self.assertEqual(L.life(c, "zorbo", asof=1), None)
        self.assertEqual(L.life(c, "zorbo", asof=39).status, "dormant")

    def test_borrowing_names_exposure_not_proof(self) -> None:
        t = lambda d: T0 + timedelta(days=d)
        uses = {"zorbo": [(1, 1, 7, t(0)), (2, 2, 7, t(3)), (3, 1, 7, t(4)), (4, 3, 8, t(5)), (5, 2, 7, t(40))]}
        self.assertEqual(L.borrowing(uses, "zorbo"), [(2, 1, 2, 1), (3, None, 4, None)])


class ReportTest(unittest.TestCase):
    def test_report_on_synthetic_history(self) -> None:
        from zoneinfo import ZoneInfo
        from panoptibot.observer import facts as F
        from panoptibot.observer import lore_report
        weeks = {w: list(FILLER) for w in range(10)}
        for w in range(3, 10):
            weeks[w] += [(1 + k % 3, "zorbo time") for k in range(4)]
        msgs = [F.Msg(mid, a, 7, at, None, text, False) for mid, a, at, text in chat(weeks)]
        h = F.History(ZoneInfo("UTC"), msgs, {1: "ann", 2: "ben", 3: "cyd"}, {7: ("general", None)}, {})
        page, counts = lore_report.build(h)
        self.assertIn("zorbo", page)
        self.assertGreaterEqual(counts["terms_shown"], 1)
        self.assertIn("Order is not influence", page)
        self.assertEqual(len(counts["exposure_pooled"]), 4)
        page, _ = lore_report.build(h, {"zorbo time": "unknown_to_me"})
        self.assertIn("unknown to me", page)


class OriginTest(unittest.TestCase):
    def test_elongation_and_arrival(self) -> None:
        rows = chat({0: [(1, "soooo good"), (2, "soooo"), (3, "blorpy")], 1: [(1, "blorpy")],
                     5: [(2, "blorpy"), (1, "soooo")], 6: [(3, "soooo")]})
        c = L.count(rows, week_of, min_total=1)
        self.assertEqual(L.origin(c, "soooo")["variant_of"], "so")
        self.assertEqual(L.origin(c, "blorpy")["label"], "one or two first users, spread later")
        rows = chat({0: [(a, "glimbo") for a in (1, 2, 3, 4)]})
        self.assertTrue(L.origin(L.count(rows, week_of, min_total=1), "glimbo")["label"].startswith("arrived with 4"))


class ExposureTest(unittest.TestCase):
    def test_exposed_and_unexposed_person_weeks(self) -> None:
        # ann coins it in channel 7; ben (also in 7) picks it up a week later; cyd posts only in channel 8, never
        uses = [(1, 1, 7, T0), (2, 2, 7, T0 + timedelta(days=7))]
        active = {0: {1: {7}, 2: {7}, 3: {8}}, 1: {1: {7}, 2: {7}, 3: {8}}, 2: {1: {7}, 2: {7}, 3: {8}}}
        ae, pe, au, pu = L.exposure(uses, active, week_of)
        self.assertEqual((ae, pe), (1, 1))        # ben, week 1: exposed by ann in week 0, adopts
        self.assertEqual((au, pu), (0, 2))        # cyd in weeks 1 and 2: never exposed, never adopts
        self.assertEqual(L.exposure([], active, week_of), (0, 0, 0, 0))


class LoreHistoryTest(unittest.TestCase):
    def test_anniversary_and_adoption_mark(self) -> None:
        from zoneinfo import ZoneInfo
        from panoptibot.observer import facts as F
        weeks = {w: list(FILLER) for w in range(27)}
        weeks[0] += [(1, "zorbo"), (2, "zorbo"), (3, "zorbo"), (1, "zorbo")]
        weeks[26] += [(2, "zorbo"), (3, "zorbo")]
        for k, w in ((4, 20), (5, 21), (6, 26)):    # "blorpy" reaches its fifth person in week 26
            weeks[w] += [(k, "blorpy"), (1, "blorpy"), (2, "blorpy")]
        msgs = [F.Msg(mid, a, 7, at, None, text, False) for mid, a, at, text in chat(weeks)]
        h = F.History(ZoneInfo("UTC"), msgs, {k: f"p{k}" for k in range(1, 10)}, {7: ("general", None)}, {})
        c = L.count([(m.id, m.author, m.at, m.text) for m in msgs], week_of)
        got = {f.key: f for f in F.lore_history(h, None, c, 26)}
        self.assertIn("lore_age:zorbo:26", got)
        self.assertEqual(got["lore_age:zorbo:26"].values["people_ever"], 3)
        self.assertTrue(any(k.startswith("lore_people:blorpy:") for k in got))


class LogOddsTest(unittest.TestCase):
    def test_symmetric_and_zero_for_equal_rates(self) -> None:
        self.assertAlmostEqual(L.log_odds(10, 1000, 10, 1000, 1.0, 100.0), 0.0)
        self.assertAlmostEqual(L.log_odds(20, 1000, 10, 1000, 1.0, 100.0),
                               -L.log_odds(10, 1000, 20, 1000, 1.0, 100.0))


class SurpriseTest(unittest.TestCase):
    def test_tail_probability(self) -> None:
        self.assertEqual(L.poisson_surprise(2, 3.0), 0.0)                     # fewer than expected: no surprise
        self.assertAlmostEqual(L.poisson_surprise(1, 0.5), -math.log10(1 - math.exp(-0.5)), places=9)
        self.assertGreater(L.poisson_surprise(4, 0.001), L.poisson_surprise(4, 0.1))


if __name__ == "__main__":
    unittest.main()


class PrivateSettingsTest(unittest.TestCase):
    def test_server_note_and_languages_come_from_env(self):
        from unittest import mock
        from panoptibot.observer import lore, writer
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(lore.langs(), ("en",))
            self.assertNotIn("{server_note}", writer.voice())
            plain = writer.prompt_sha()
        with mock.patch.dict(os.environ, {"OBSERVER_LANGS": "en, xx", "OBSERVER_SERVER_NOTE": "Invented note."}):
            self.assertEqual(lore.langs(), ("en", "xx"))
            self.assertIn("unimpressed. Invented note.", writer.voice())
            self.assertNotEqual(writer.prompt_sha(), plain)
