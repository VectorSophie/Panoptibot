"""Lore statistics on synthetic chat: tokenising, the informative-prior log-odds, adoption and revival."""
import math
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


class SurpriseTest(unittest.TestCase):
    def test_tail_probability(self) -> None:
        self.assertEqual(L.poisson_surprise(2, 3.0), 0.0)                     # fewer than expected: no surprise
        self.assertAlmostEqual(L.poisson_surprise(1, 0.5), -math.log10(1 - math.exp(-0.5)), places=9)
        self.assertGreater(L.poisson_surprise(4, 0.001), L.poisson_surprise(4, 0.1))


if __name__ == "__main__":
    unittest.main()
