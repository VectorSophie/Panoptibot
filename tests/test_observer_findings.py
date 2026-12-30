"""Discovery families on small synthetic histories: each finds its planted case and ignores its control.
Every name, word and message here is invented."""
import unittest
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from panoptibot.observer import facts as F
from panoptibot.observer import findings as FD

T0 = datetime(2026, 1, 5, 12, tzinfo=UTC)          # a Monday
NAMES = {1: "ann", 2: "ben", 3: "cyd", 4: "dee", 5: "eli"}


class Builder:
    def __init__(self):
        self.msgs, self.reactions, self.next = [], {}, 1

    def add(self, author, text, at, channel=1, reply_to=None, media=False, mentions=()):
        m = F.Msg(self.next, author, channel, at, reply_to, text, media, tuple(mentions))
        self.msgs.append(m)
        self.next += 1
        return m

    def filler(self, weeks=20, per_day=6):
        for d in range(weeks * 7):
            for k in range(per_day):
                self.add(1 + (d + k) % 5, f"ordinary words number {k} today", T0 + timedelta(days=d, hours=k))

    def history(self):
        self.msgs.sort(key=lambda m: (m.at, m.id))
        return F.History(ZoneInfo("UTC"), self.msgs, dict(NAMES), {1: ("general", None), 2: ("other", None)},
                         self.reactions)


class FindingsTest(unittest.TestCase):
    def fam(self, h, family):
        names = frozenset(NAMES.values())
        return [f for f in FD.discover(h, names, only=(family,)) if f.family == family]

    def test_callbacks(self):
        b = Builder()
        old = b.add(1, "the original remark", T0)
        b.add(2, "replying much later", T0 + timedelta(days=40), reply_to=old.id)
        recent = b.add(3, "a recent remark", T0 + timedelta(days=41))
        b.add(4, "replying soon after", T0 + timedelta(days=45), reply_to=recent.id)
        b.add(5, f"see https://discord.com/channels/1/1/{old.id}", T0 + timedelta(days=60))
        got = self.fam(b.history(), "callback")
        self.assertEqual(sorted((f.values["how"], f.values["days"]) for f in got), [("link", 60), ("reply", 40)])
        self.assertEqual(got[0].messages[0], old.id)

    def test_resurfaced_needs_silence(self):
        b = Builder()
        b.add(1, "behold the glorbo zestwick", T0)
        b.add(2, "someone else here", T0 + timedelta(hours=1))
        b.add(3, "truly a glorbo zestwick", T0 + timedelta(hours=2))      # a shared reference before the silence
        b.add(2, "the glorbo zestwick returns", T0 + timedelta(days=120))
        b.add(3, "a frumblequist marvel", T0)
        for d in range(10, 100, 9):                        # the word stays in use: a topic, not a resurfacing
            b.add(4, "frumblequist again", T0 + timedelta(days=d))
        b.add(5, "a frumblequist marvel", T0 + timedelta(days=121))
        got = self.fam(b.history(), "resurfaced")
        phrases = {f.values["phrase"] for f in got}
        self.assertIn("glorbo zestwick", phrases)
        self.assertFalse(any("frumblequist" in p for p in phrases))
        g = next(f for f in got if f.values["phrase"] == "glorbo zestwick")
        self.assertTrue(g.values["by_someone_present"])

    def test_habit_against_own_replies_and_everyone_else(self):
        b = Builder()
        t = T0
        for k in range(40):                                # ann answers questions with zorpity, ben echoes freely
            t += timedelta(days=1)
            q = b.add(3, f"is this question number {k}?", t)
            b.add(1, "zorpity" if k % 4 else "maybe so", t + timedelta(minutes=1), reply_to=q.id)
            s = b.add(4, f"plain statement number {k}", t + timedelta(hours=2))
            b.add(1, "fine then", t + timedelta(hours=2, minutes=1), reply_to=s.id)
            b.add(2, "blimpish", t + timedelta(hours=3, minutes=1), reply_to=q.id)
            b.add(2, "blimpish", t + timedelta(hours=4), reply_to=s.id)
        got = self.fam(b.history(), "habit")
        keys = {(f.people[0], f.values["expression"], f.values["situation"]) for f in got}
        self.assertIn((1, "zorpity", "a question"), keys)
        self.assertFalse(any(e == "blimpish" for _, e, _ in keys))

    def test_ritual_weekday(self):
        b = Builder()
        b.filler(weeks=14)
        for w in range(12):
            b.add(1 + w % 2, "snackrifice time", T0 + timedelta(weeks=w, days=4, hours=8))    # Fridays, 20:00
        got = self.fam(b.history(), "ritual")
        self.assertTrue(any(f.values.get("expression") == "snackrifice" and f.values.get("weekday") == "Friday"
                            for f in got))

    def test_records_only_when_broken(self):
        b = Builder()
        t = T0
        for who in (1, 2, 3, 1):
            t += timedelta(seconds=20)
            b.add(who, "wobble", t)
        t += timedelta(days=3)
        for who in (1, 2, 3, 4, 5, 2):
            t += timedelta(seconds=20)
            b.add(who, "wobble wobble", t)
        b.add(4, "gloop indeed", t + timedelta(days=1))
        b.add(5, "Gloop  indeed", t + timedelta(days=1, seconds=4))
        got = self.fam(b.history(), "record")
        chains = [f for f in got if f.values["record"] == "chain"]
        self.assertEqual([(f.values["value"], f.values["previous_record"]) for f in chains], [(5, 3)])

    def test_attempts_and_first_success(self):
        b = Builder()
        for k, answered in enumerate([0, 1, 0, 0, 4]):
            at = T0 + timedelta(weeks=k)
            b.add(1, "anyone wanna play skrumbleball", at)
            for j in range(answered):
                b.add(2 + j, "ok", at + timedelta(minutes=5))
        got = self.fam(b.history(), "attempt")
        last = max(got, key=lambda f: f.values["attempt_number"])
        self.assertEqual((last.values["activity_word"], last.values["attempt_number"], last.values["first_success"]),
                         ("skrumbleball", 5, True))

    def test_reposts(self):
        b = Builder()
        b.add(1, "look https://www.youtube.com/watch?v=abc123&t=5", T0)
        b.add(2, "https://youtu.be/abc123", T0 + timedelta(days=50))
        b.add(3, "https://example.org/a", T0)
        b.add(4, "https://example.org/a", T0 + timedelta(days=3))
        got = self.fam(b.history(), "repost")
        self.assertEqual([(f.values["days"], f.values["site"]) for f in got], [(50, "youtube")])

    def test_reaction_habit(self):
        b = Builder()
        for k in range(80):                                # ann gives X to ben only, Y to everyone else
            m = b.add(2 + k % 4, f"message {k}", T0 + timedelta(hours=k))
            b.reactions[m.id] = [(1, "X" if m.author == 2 else "Y")]
        got = self.fam(b.history(), "reaction")
        self.assertEqual({(f.people[0], f.values["emoji"], f.people[1]) for f in got}, {(1, "X", 2)})

    def test_prediction_link(self):
        b = Builder()
        b.add(1, "the snorbleflux zindlepatch will drop on friday", T0)
        b.add(2, "the snorbleflux zindlepatch is out", T0 + timedelta(days=4))
        b.add(1, "called it", T0 + timedelta(days=4, minutes=1))
        b.add(3, "called it", T0 + timedelta(days=9))         # nothing earlier to link
        got = self.fam(b.history(), "prediction")
        self.assertEqual([(f.people, f.values["days"]) for f in got], [([1], 4)])

    def test_shift_hour_and_channel_never_drop(self):
        b = Builder()
        for month in range(6):                             # five months of afternoons in general, then nights in other
            for d in range(25):
                at = T0 + timedelta(days=30 * month + d)
                if month < 5:
                    for k in range(3):
                        b.add(1, f"afternoon note {k}", at.replace(hour=14 + k))
                else:
                    for k in range(3):
                        b.add(1, f"night note {k}", at.replace(hour=1 + k), channel=2)
        got = self.fam(b.history(), "shift")
        self.assertEqual(sorted(f.values["change"] for f in got), ["home channel", "typical hour"])
        self.assertFalse(any("drop" in f.key or f.values.get("change") == "messages" for f in got))

    def test_hypergeom_tail(self):
        self.assertAlmostEqual(FD.hypergeom_sf(0, 10, 3, 4), 1.0)
        self.assertAlmostEqual(FD.hypergeom_sf(3, 10, 3, 3), 1 / 120)


if __name__ == "__main__":
    unittest.main()
