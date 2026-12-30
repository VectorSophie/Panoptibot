"""Weekly Observer: the verifier keeps the narrator to its evidence, selection respects the screen and the floor,
and a full build over a synthetic server writes private files and withdraws a section whose evidence is deleted.
All messages and names are synthetic; the model is a deterministic stand-in."""
import json
import os
import re
import stat
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.observer import editor as ED
from panoptibot.observer import issue as OI
from panoptibot.observer import writer as W

ITEM = {"key": "reacted:5", "kind": "reactions", "values": {"person": "ann", "reactors": 7, "channel": "general"},
        "lines": ["ann: the soup is load-bearing"]}
NAMES = ["ann", "ben", "cyd"]
OK = ("The soup discourse reached its natural conclusion when ann declared it structural, a claim 7 separate people "
      "endorsed with reactions in general and nobody has yet tried to verify. Engineers were not consulted at any "
      "point, and the soup itself has declined to comment on its new responsibilities.")


class VerifyTest(unittest.TestCase):
    def test_list_headlines_are_recognised(self) -> None:
        self.assertTrue(W.LISTY.search("A soup crisis, a bread schism, and a quiet Tuesday"))
        self.assertTrue(W.LISTY.search("Soup, bread and silence"))
        self.assertFalse(W.LISTY.search("The week the soup became load-bearing"))
        self.assertIn("Earlier headlines", W.ISSUE_PROMPT)

    def test_numbers_in_words_are_checked(self) -> None:
        item = {"values": {"people": 3}, "lines": []}
        body = "Three people spent an afternoon on it, and one of them insisted the matter was settled. " * 2
        self.assertEqual(W.verify(body, item, NAMES), [])
        problems = W.verify(body.replace("Three", "Twelve"), item, NAMES)
        self.assertTrue(any("Twelve (12)" in p for p in problems), problems)
        self.assertTrue(any("twice" in p for p in W.verify(body + " It happened twice.", item, NAMES)))

    def test_a_grounded_section_passes(self) -> None:
        self.assertEqual(W.verify(OK, ITEM, NAMES), [])
        self.assertEqual(W.verify(OK.replace("declared it structural", "said \"the soup is load-bearing\""), ITEM,
                                  NAMES), [])

    def test_invented_numbers_quotes_and_people_fail(self) -> None:
        self.assertTrue(any("number 9" in p for p in W.verify(OK.replace(" 7 ", " 9 "), ITEM, NAMES)))
        self.assertTrue(any("quotation" in p for p in W.verify(OK + ' Then she said "soup is life".', ITEM, NAMES)))
        self.assertTrue(any("ben is named" in p for p in W.verify(OK.replace("nobody", "ben"), ITEM, NAMES)))

    def test_banned_style_fails(self) -> None:
        self.assertTrue(any("banned" in p for p in W.verify(OK.replace(",", " \u2014", 1), ITEM, NAMES)))
        self.assertTrue(any("banned" in p for p in W.verify(OK + " Let's dive in.", ITEM, NAMES)))
        self.assertTrue(any("exclamation" in p for p in W.verify(OK + " Wow! Amazing!", ITEM, NAMES)))
        quoted = {**ITEM, "lines": ["ann: the soup is load-bearing!! \u2014 trust me"]}
        self.assertEqual(W.verify(OK + ' She said "the soup is load-bearing!! \u2014 trust me".', quoted, NAMES), [])


def cand(key, kind="incident", score=0.0, publishable=True, ent=2, people=(1,), **values):
    c = ED.Candidate(key, kind, {"messages": 40, "people": 4, "reactions": 6, "laugh_rate": 0.2, **values}, "m",
                     list(people), [1], [], [{"n": 1, "id": 1, "author": "ann", "at": "", "text": "x"}], score)
    c.screen = {"publishable": publishable, "categories": [] if publishable else ["grief"], "unsafe_lines": [],
                "reason": ""}
    c.read = {"entertainment": ent, "hook": "", "best_lines": [1]} if kind == "incident" else None
    return c


class ClausesTest(unittest.TestCase):
    def test_a_false_claim_beside_a_true_one_is_checked_alone(self) -> None:
        from panoptibot.observer import minimal as MN
        self.assertEqual(MN.clauses("Kit suggested the map and Moss set the time."),
                         ["Kit suggested the map.", "Moss set the time."])
        self.assertEqual(MN.clauses("The cat beat the lock; nobody was surprised."),
                         ["The cat beat the lock.", "nobody was surprised."])
        self.assertEqual(MN.clauses("Salt and pepper."), ["Salt and pepper."])     # too short to split


class SelectTest(unittest.TestCase):
    def test_screen_floor_novelty_and_quiet_weeks(self) -> None:
        cs = [cand("conv:1"), cand("conv:2", publishable=False), cand("conv:3", ent=0),
              cand("lore:x", "lore", 0.9, people=(2,)), cand("lore:y", "lore", 0.1, people=(3,)),
              cand("volume", "volume", 0.0), cand("term:old", "lore_new", 0.8, people=(4,))]
        summary = ED.select(cs, [{"selected": [{"key": "term:old"}]}])
        chosen = {c.key for c in cs if c.selected}
        self.assertEqual(chosen, {"conv:1", "lore:x", "volume"})
        why = {c.key: c.why_not for c in cs}
        self.assertTrue(why["conv:2"].startswith("sensitive: grief"))
        self.assertIn("nothing to feature", why["conv:3"])
        self.assertIn("below the floor", why["lore:y"])
        self.assertIn("recent issue", why["term:old"])                 # 0.8 * 0.3 falls under the floor
        self.assertTrue(summary["quiet"])                                # two items: a short issue, not padding


class WriterFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_failed_issue_call_falls_back_to_sections(self) -> None:
        class Broken(FakeModel):
            async def json(self, prompt, schema, **kw):
                return None if "sections" in schema["properties"] else await super().json(prompt, schema, **kw)
        items = [{"key": "ledger", "kind": "ledger", "values": {}, "lines": []},
                 {"key": "x", "kind": "lore", "values": {"term": "zorbo"}, "lines": []}]
        out = await W.write(Broken(), "2026-W10", items, [], NAMES)
        self.assertTrue(out["whole_issue_failed"])
        self.assertEqual([s["item"] for s in out["sections"]], ["ledger", "x"])
        self.assertTrue(all(s["ok"] for s in out["sections"]))
        self.assertTrue(all(s.get("written_alone") for s in out["sections"]))
        self.assertEqual([(c["think"], c["valid"]) for c in out["calls"]], [(True, False), (False, False)])
        self.assertEqual(out["calls"][-1]["sections_returned"], 0)


class FakeModel:
    """Deterministic stand-in for the local model: publishes everything except text containing 'grave', rates
    every exchange 2, and writes sections that pass the verifier."""
    model = "fake"

    class usage:
        calls = 0

        @staticmethod
        def as_dict():
            return {"calls": FakeModel.usage.calls}

    async def json(self, prompt, schema, **_):
        FakeModel.usage.calls += 1
        props = schema["properties"]
        body = ("Synthetic section text for the test, written plainly and without any numbers so that the verifier "
                "has nothing to object to, and long enough to pass the length check.")
        if "publishable" in props:
            return {"publishable": "grave" not in prompt, "categories": [] if "grave" not in prompt else ["grief"],
                    "unsafe_lines": [], "reason": "synthetic"}
        if "entertainment" in props:
            return {"entertainment": 2, "hook": "synthetic hook", "best_lines": [1, 2]}
        if "worth_including" in props:                 # discovery (minimal layout)
            return {"worth_including": True, "observation": "A synthetic observation about the saga.",
                    "grounding": [1, 2], "format": "exchange", "exchange": [1, 2], "needs_setup": False,
                    "strength": 2, "why_not": ""}
        if "verdict" in props:
            return {"verdict": "supported", "problem": ""}
        if "pick" in props:                            # the side with the synthetic running joke wins
            a, b = prompt.split("\n\nB:\n", 1)
            return {"pick": "A" if "zorbly" in a else "B"}
        if "picks" in props:
            return {"picks": [1]}
        if "sections" in props:
            keys = json.loads(prompt[prompt.index("Items:\n") + 7:])
            return {"headline": "A synthetic week", "closing": "",
                    "sections": [{"item": i["key"], "heading": "Heading", "body": body} for i in keys]}
        return {"heading": "Heading", "body": body}


TZ = ZoneInfo("UTC")
WEEK = "2026-W10"               # Monday 2026-03-02


@requires_db
class BuildTest(unittest.IsolatedAsyncioTestCase):
    async def test_build_writes_private_files_and_privacy_withdraws(self) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute("""
                    INSERT INTO channels (id, name, kind, in_scope) VALUES (1, 'general', 'TextChannel', true);
                    INSERT INTO members (id, display_name, is_bot) VALUES (10, 'ann', false), (11, 'ben', false),
                                                                          (12, 'cyd', false)""")
                start = datetime(2026, 3, 2, tzinfo=UTC)
                mid = 1
                for w in range(-9, 1):                       # nine weeks of history and the focal week
                    for k in range(30):
                        text = "zorbly indeed" if w == 0 and k < 12 else f"ordinary chatter number {k}"
                        await conn.execute(
                            "INSERT INTO messages (id, channel_id, author_id, created_at, content, content_state,"
                            " source, reply_to_id) VALUES (%s, 1, %s, %s, %s, 'stored', 'live', %s)",
                            (mid, 10 + k % 3, start + timedelta(weeks=w, hours=k), text, mid - 1 if k % 4 == 1 else None))
                        mid += 1
                focal = list(range(mid - 30, mid))
                (cid,), = await (await conn.execute(
                    "INSERT INTO analysis.conversations (container_id, title, text_source_ids)"
                    " VALUES (1, 'a synthetic saga', %s) RETURNING id", (focal[:3],))).fetchall()
                for m in focal:
                    await conn.execute("INSERT INTO analysis.assignments (message_id, conversation_id, decision)"
                                       " VALUES (%s, %s, 'join')", (m, cid))
                for m, who in ((focal[3], 11), (focal[3], 12), (focal[3], 10)):
                    await conn.execute("INSERT INTO reactions (message_id, user_id, emoji, source) VALUES"
                                       " (%s, %s, 'A', 'live')", (m, who))
                with tempfile.TemporaryDirectory() as d:
                    root = Path(d) / "observer"
                    issue = await OI.build(conn, FakeModel(), WEEK, TZ, root, layout="sections")
                    keys = [s["item"] for s in issue["text"]["sections"]]
                    self.assertEqual(keys[0], "ledger")
                    self.assertIn("conv:" + str(cid), keys)
                    self.assertTrue(all(s["ok"] for s in issue["text"]["sections"]))
                    self.assertIn("term:zorbly", {c["key"] for c in issue["candidates"]})
                    self.assertEqual(stat.S_IMODE(os.stat(root / WEEK).st_mode), 0o700)
                    for f in ("issue.json", "review.html", "discord.md", "days.png", "clock.png"):
                        self.assertEqual(stat.S_IMODE(os.stat(root / WEEK / f).st_mode), 0o600, f)
                    self.assertIn("A synthetic week", (root / WEEK / "discord.md").read_text())

                    # review notes from the page are stored as labels; unknown keys are ignored
                    issue = await OI.notes(conn, root, WEEK, {"week": WEEK, "sections": {
                        f"conv:{cid}": {"verdict": "keep", "funny": "2", "misinterpreted": True, "note": "the saga note"},
                        "nope": {}}, "screen": {}, "issue": {"issue": {"narrator": "2", "missing": "the cake affair"}},
                        "left_out": {"not-a-candidate": {"should_include": True}}}, "tester")
                    last = issue["review_notes"][0]
                    self.assertEqual(list(last["sections"]), [f"conv:{cid}"])
                    self.assertEqual(last["issue"]["issue"]["narrator"], "2")
                    self.assertEqual(last["left_out"], {})                            # unknown keys are ignored
                    with self.assertRaises(ValueError):
                        await OI.notes(conn, root, WEEK, {"week": "2020-W01"}, "tester")
                    self.assertIn(f"{WEEK}/review.html", (root / "index.html").read_text())
                    self.assertEqual(stat.S_IMODE(os.stat(root / "index.html").st_mode), 0o600)
                    self.assertIn("save review notes", (root / WEEK / "review.html").read_text())

                    # a rebuild retires the incident's conversation: the draft records its successor, key unchanged
                    (succ,), = await (await conn.execute("INSERT INTO analysis.conversations (container_id) VALUES (1)"
                                                         " RETURNING id")).fetchall()
                    await conn.execute("UPDATE analysis.conversations SET status = 'retired' WHERE id = %s", (cid,))
                    await conn.execute("INSERT INTO analysis.runs (kind, code_version) VALUES ('rebuild', 'x')")
                    await conn.execute("INSERT INTO analysis.lineage (conversation_id, predecessor_id, kind, run_id)"
                                       " SELECT %s, %s, 'rebuild', max(id) FROM analysis.runs", (succ, cid))
                    await OI.refresh_all(conn, root)
                    moved = next(c for c in OI.load_issue(root, WEEK)["candidates"] if c["key"] == f"conv:{cid}")
                    self.assertEqual(moved["conversation_now"], [succ])
                    await conn.execute("UPDATE analysis.conversations SET status = 'active' WHERE id = %s", (cid,))

                    # a second screening opinion orders the review; it is stored as repeats, never as a label
                    from panoptibot.observer import facts as F
                    out = await OI.second_opinion(conn, FakeModel(), root, WEEK, await F.load(conn, TZ))
                    self.assertGreaterEqual(out["screened_again"], 1)
                    again = [c for c in OI.load_issue(root, WEEK)["candidates"] if c.get("screen_repeats")]
                    self.assertTrue(again and all(c["screen_repeats"] == [True, True] for c in again))
                    self.assertFalse(OI.load_issue(root, WEEK).get("review_notes", [])[1:])   # no labels were added

                    base = OI.snapshot(root, "b1")                         # a frozen baseline of the drafts
                    with self.assertRaises(ValueError):
                        OI.snapshot(root, "b1")
                    self.assertEqual(OI.history(root, "\uffff")[0]["week"], WEEK)   # baselines are not history
                    # a style variant's paragraph drawing on several items, filed under the ledger
                    styled = OI.load_issue(base, WEEK)
                    styled["text"] = {"headline": "h", "closing": "", "headings": False, "sections": [
                        {"item": "ledger", "items": ["ledger", f"conv:{cid}"], "heading": "", "body": "a synthetic saga",
                         "ok": True, "problems": []}]}
                    await OI.refresh(conn, root / "variants" / "style-x", styled)
                    # a card layout (experiments): an exchange card on the incident, and a fact card citing one line
                    carded = OI.load_issue(base, WEEK)
                    inc = next(c for c in carded["candidates"] if c["key"] == f"conv:{cid}")
                    carded["candidates"][carded["candidates"].index(inc)]["discovery"] = {"observation": "synthetic"}
                    carded["cards"] = [
                        {"type": "exchange", "items": [f"conv:{cid}"], "title": "", "text": "a synthetic setup",
                         "generated": True, "ok": True, "chart": "", "problems": [],
                         "lines": [{"id": focal[3], "author": "a", "label": "a", "text": "synthetic"}]},
                        {"type": "statistic", "items": ["ledger"], "title": "", "text": "a caption", "generated": False,
                         "ok": True, "chart": "", "problems": [],
                         "lines": [{"id": focal[3], "author": "a", "label": "a", "text": "synthetic"}]}]
                    await OI.refresh(conn, root / "variants" / "cards-x", carded)

                    # the minimal layout (the default): without reference examples, listwise choice
                    mini = root / "variants" / "minimal-x"
                    issue = await OI.build(conn, FakeModel(), WEEK, TZ, mini)
                    self.assertEqual(issue["layout"], "minimal")
                    self.assertEqual(issue["cards"][0]["chart"], "days.png")
                    self.assertTrue(issue["layout_notes"]["rule"].startswith("listwise"))
                    conv_card = next(k for k in issue["cards"] if k["items"] == [f"conv:{cid}"])
                    self.assertEqual(conv_card["text"], "A synthetic observation about the saga.")
                    self.assertTrue(conv_card["lines"] and conv_card["generated"])
                    self.assertTrue(all(not k["generated"] for k in issue["cards"] if k is not conv_card))
                    self.assertIn("Minimal layout", (mini / WEEK / "review.html").read_text())
                    self.assertIn("A synthetic observation", (mini / WEEK / "discord.md").read_text())
                    # with a reference example: chosen when it wins both orders against it
                    (mini / "references.json").write_text(json.dumps([{"key": "ref", "messages": [1, 2, 3],
                                                                        "chosen_by": "test", "note": "synthetic"}]))
                    issue = await OI.build(conn, FakeModel(), WEEK, TZ, mini)
                    self.assertTrue(issue["layout_notes"]["rule"].startswith("beats"))
                    chosen = next(c for c in issue["candidates"] if c["key"] == f"conv:{cid}")
                    self.assertEqual((chosen["selected"], chosen["reference_wins"]), (True, 1))
                    # a reference example in its own week is chosen without being compared with itself
                    (mini / "references.json").write_text(json.dumps([{"key": f"conv:{cid}", "messages": [1, 2, 3],
                                                                        "chosen_by": "test", "note": "synthetic"}]))
                    issue = await OI.build(conn, FakeModel(), WEEK, TZ, mini)
                    self.assertTrue(next(c for c in issue["candidates"] if c["key"] == f"conv:{cid}")["selected"])
                    issue = await OI.notes(conn, mini, WEEK, {"week": WEEK, "sections": {
                        f"conv:{cid}": {"verdict": "keep"}}}, "tester")             # marks on a card are kept
                    self.assertEqual(list(issue["review_notes"][-1]["sections"]), [f"conv:{cid}"])

                    # a member deletes a message the incident rests on: the section is withdrawn everywhere
                    await conn.execute("UPDATE messages SET deleted_at = now(), content = NULL, raw = NULL,"
                                       " content_state = 'deleted' WHERE id = %s", (focal[3],))
                    self.assertEqual(await OI.refresh_all(conn, root), 5)   # the drafts, the baseline, the variants
                    self.assertTrue(OI.load_issue(root / "variants" / "style-x", WEEK)["text"]["sections"][0]["withdrawn"])
                    after = OI.load_issue(root / "variants" / "cards-x", WEEK)
                    self.assertTrue(after["cards"][0]["withdrawn"])            # its item was withdrawn
                    self.assertEqual(after["cards"][1]["lines"], [])           # the line went, the caption stays
                    self.assertEqual(after["cards"][1]["text"], "a caption")
                    self.assertNotIn("discovery", next(c for c in after["candidates"] if c["key"] == f"conv:{cid}"))
                    self.assertNotIn("synthetic setup", (root / "variants" / "cards-x" / WEEK / "discord.md").read_text())
                    self.assertNotIn("a synthetic saga", (base / WEEK / "issue.json").read_text())
                    self.assertIn("Frozen copy", (base / WEEK / "review.html").read_text())
                    self.assertNotIn("<script>", (base / WEEK / "review.html").read_text())
                    self.assertIn("baselines/b1/" + WEEK, (root / "index.html").read_text())
                    after = OI.load_issue(root, WEEK)
                    sec = next(s for s in after["text"]["sections"] if s["item"] == f"conv:{cid}")
                    self.assertTrue(sec["withdrawn"])
                    self.assertEqual(sec["body"], "")
                    stored = (root / WEEK / "issue.json").read_text()
                    self.assertNotIn(f'"id": {focal[3]},', stored)
                    self.assertNotIn("a synthetic saga", stored)
                    self.assertNotIn("the saga note", stored)                    # notes about it go too
                    with self.assertRaises(ValueError):
                        await OI.approve(conn, root, WEEK, "test")   # still holds the withdrawn section
                    self.assertFalse(re.search(r"approved by", (root / WEEK / "review.html").read_text()))


if __name__ == "__main__":
    unittest.main()


@requires_db
class ChronicleTest(unittest.IsolatedAsyncioTestCase):
    async def test_later_evidence_raises_significance_only_as_of(self) -> None:
        from panoptibot.observer import chronicle as C
        from panoptibot.observer import facts as F
        from panoptibot.observer import lore as L
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute("""
                    INSERT INTO channels (id, name, kind, in_scope) VALUES (1, 'general', 'TextChannel', true);
                    INSERT INTO members (id, display_name, is_bot) VALUES (10, 'ann', false), (11, 'ben', false),
                                                                          (12, 'cyd', false)""")
                t0 = datetime(2026, 3, 2, tzinfo=UTC)
                plan = [(1, 0, "the zorbo begins"), (2, 0, "zorbo indeed"), (3, 0, "what is a zorbo"),
                        (4, 0, "fine weather"), (5, 0, "very fine"),                         # a second, plain one
                        (6, 10, "remember the zorbo"), (7, 10, "zorbo forever"), (8, 10, "zorbo zorbo"),
                        (9, 20, "zorbo again"), (10, 20, "yes zorbo")]                    # after the horizon
                for mid, day, text in plan:
                    await conn.execute(
                        "INSERT INTO messages (id, channel_id, author_id, created_at, content, content_state, source,"
                        " reply_to_id) VALUES (%s, 1, %s, %s, %s, 'stored', 'live', %s)",
                        (mid, 10 + mid % 3, t0 + timedelta(days=day, minutes=mid), text, 1 if mid == 6 else None))
                convs = []
                for members in ((1, 2, 3), (4, 5), (6, 7, 8)):
                    (cid,), = await (await conn.execute(
                        "INSERT INTO analysis.conversations (container_id) VALUES (1) RETURNING id")).fetchall()
                    convs.append(cid)
                    for m in members:
                        await conn.execute("INSERT INTO analysis.assignments (message_id, conversation_id, decision)"
                                           " VALUES (%s, %s, 'join')", (m, cid))
                await conn.execute("INSERT INTO analysis.relations (a_id, b_id, kind, origin) VALUES"
                                   " (%s, %s, 'references', 'run')", (convs[0], convs[2]))
                h = await F.load(conn, TZ)
                counts = L.count([(m.id, m.author, m.at, m.text) for m in h.msgs],
                                 lambda at: (at - timedelta(days=at.weekday())).date())
                later = {e.key: e for e in await C.conversations(conn, h, counts, t0 + timedelta(days=30))}
                before = {e.key: e for e in await C.conversations(conn, h, counts, t0 + timedelta(days=7))}
            first = later[f"conv:{convs[0]}"]
            self.assertEqual([r["kind"] for r in first.evidence["later_relations"]], ["references"])
            self.assertEqual(first.evidence["replies_in_from_later"], [6])
            self.assertTrue(first.horizon_complete)
            self.assertFalse(before[f"conv:{convs[0]}"].horizon_complete)
            self.assertEqual(first.evidence["lore_first_observed_here"][0]["uses_since"], 3)   # day 20 is past it
            self.assertGreater(first.significance, later[f"conv:{convs[1]}"].significance)
            self.assertEqual(before[f"conv:{convs[0]}"].significance, 0.0)      # nothing later existed yet
            self.assertNotIn(f"conv:{convs[2]}", before)
            snap = C.snapshot(list(later.values()), t0, C.snapshot(list(before.values()), t0, None))
            self.assertEqual([c["key"] for c in snap["changed"]], [f"conv:{convs[0]}"])

    def test_a_sleeper_needs_two_pieces_of_evidence(self) -> None:
        from panoptibot.observer import chronicle as C
        at = datetime(2026, 3, 2, tzinfo=UTC)
        thin = {"later_relations": [{"kind": "references"}], "replies_in_from_later": [], "lore_first_observed_here": []}
        thick = dict(thin, replies_in_from_later=[5])
        events = [C.Event("conv:1", "conversation", at, None, "general", [], 0.2, 1.0, thin),
                  C.Event("conv:2", "conversation", at, None, "general", [], 0.2, 1.0, thick),
                  C.Event("conv:3", "conversation", at, None, "general", [], 0.9, 0.5, thin)]
        C.mark_sleepers(events)
        self.assertEqual([e.sleeper for e in events], [False, True, False])

    def test_spearman(self) -> None:
        from panoptibot.observer import chronicle as C
        self.assertAlmostEqual(C.spearman([1, 2, 3, 4], [10, 20, 30, 40]), 1.0)
        self.assertAlmostEqual(C.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
