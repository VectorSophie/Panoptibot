"""Regression audit of the Weekly Observer screen, independent of the code it audits.

Two failures happened in real drafts (2026-12-30):
1. Exclusions were numbered against one message set (a quoted message with its neighbours) and applied to another
   (the fact's own lines), so a screen that excluded the quoted message excluded nothing.
2. Excluded material came back through text written from the whole conversation (title, description, the editor's
   hook) that later stages read.

The auditor here does not call `editor.screened_out`, `editor.safe_lines` or the `unsafe_ids` mapping. It reads the
screen prompts the model actually received, takes the line numbers the model answered, and finds the excluded
messages by their text in the corpus this test inserted. The stand-in model echoes every marker word it reads into
whatever it writes, so any excluded text that reaches a later prompt shows up in the output too. The audit then
checks every later prompt, the cards, the publication text and the evidence lines against that permitted set.

Everything is synthetic: names, messages and marker words are made up.
"""
import asyncio
import json
import re
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

from dbtest import fresh_database, requires_db
from panoptibot.observer import editor as ED
from panoptibot.observer import issue as OI

MARK = re.compile(r"\b[A-Z]{3,}SECRET\b")
LINE = re.compile(r"^\[(\d+)\] [^:\n]+: (.*)$", re.M)
TZ = ZoneInfo("UTC")
WEEK = "2026-W10"


class EchoModel:
    """Screens out every line that carries a marker word and otherwise publishes; everything it writes repeats the
    marker words of its prompt, and every exchange it picks is every line it was shown."""
    model = "echo"

    class usage:
        @staticmethod
        def as_dict():
            return {}

    def __init__(self):
        self.calls = []

    async def json(self, prompt, schema, **kw):
        props = schema["properties"]
        marks = " ".join(sorted(set(MARK.findall(prompt))))
        numbers = [int(n) for n, _ in LINE.findall(prompt)]
        if "publishable" in props:
            out = {"publishable": True, "categories": [], "reason": "synthetic",
                   "unsafe_lines": [int(n) for n, text in LINE.findall(prompt) if MARK.search(text)]}
            kind = "screen"
        elif "worth_including" in props:
            out = {"worth_including": True, "observation": f"A synthetic observation {marks}".strip() + ".",
                   "grounding": numbers[:2], "format": "exchange", "exchange": numbers, "needs_setup": False,
                   "strength": 2, "why_not": ""}
            kind = "discover"
        elif "entertainment" in props:
            out, kind = {"entertainment": 2, "hook": f"synthetic hook {marks}", "best_lines": numbers[:4]}, "read"
        elif "verdict" in props:
            out, kind = {"verdict": "supported", "problem": ""}, "grounded"
        elif "pick" in props:
            out, kind = {"pick": "A"}, "pair"
        elif "picks" in props:
            out, kind = {"picks": [1, 2, 3]}, "list"
        elif "sections" in props:
            keys = json.loads(prompt[prompt.index("Items:\n") + 7:])
            body = (f"Synthetic section text {marks} written plainly without numbers so the verifier has nothing to "
                    "object to and long enough to pass the length check of the writer.")
            out = {"headline": f"A synthetic week {marks}".strip(), "closing": "",
                   "sections": [{"item": i["key"], "heading": "Heading", "body": body} for i in keys]}
            kind = "write"
        else:
            out, kind = {"heading": "Heading", "body": f"Synthetic body {marks}"}, "write"
        self.calls.append({"kind": kind, "prompt": prompt, "answer": out, "temperature": kw.get("temperature")})
        return out


async def synthetic_server(conn) -> dict[int, str]:
    """Ten weeks of ordinary chat and, in the focal week, one conversation with a line that must not be quoted
    and a most-reacted message that must not be quoted either. Returns the corpus, id -> text."""
    await conn.execute("""
        INSERT INTO channels (id, name, kind, in_scope) VALUES (1, 'general', 'TextChannel', true);
        INSERT INTO members (id, display_name, is_bot) VALUES (10, 'ann', false), (11, 'ben', false),
                                                              (12, 'cyd', false)""")
    start, corpus, mid = datetime(2026, 3, 2, tzinfo=UTC), {}, 1
    for w in range(-9, 1):
        for k in range(30):
            if w == 0 and k == 6:
                text = "the QUUXSECRET part nobody should quote"
            elif w == 0 and k == 14:
                text = "a reacted ZEBRASECRET message the screen excludes"
            elif w == 0 and k < 12:
                text = f"zorbly indeed, round {k}"
            else:
                text = f"ordinary chatter number {k} in week {w}"
            await conn.execute(
                "INSERT INTO messages (id, channel_id, author_id, created_at, content, content_state, source,"
                " reply_to_id) VALUES (%s, 1, %s, %s, %s, 'stored', 'live', %s)",
                (mid, 10 + k % 3, start + timedelta(weeks=w, hours=k), text, mid - 1 if k % 4 == 1 else None))
            corpus[mid] = text
            mid += 1
    focal = list(range(mid - 30, mid))
    # a title and description written from the whole conversation, excluded line included
    (cid,), = await (await conn.execute(
        "INSERT INTO analysis.conversations (container_id, title, description, text_source_ids) VALUES"
        " (1, 'the QUUXSECRET saga', 'they discussed the QUUXSECRET part at length', %s) RETURNING id",
        (focal[:20],))).fetchall()
    for m in focal[:20]:
        await conn.execute("INSERT INTO analysis.assignments (message_id, conversation_id, decision)"
                           " VALUES (%s, %s, 'join')", (m, cid))
    for who in (10, 11, 12):
        await conn.execute("INSERT INTO reactions (message_id, user_id, emoji, source) VALUES (%s, %s, 'A', 'live')",
                           (focal[14], who))
    return corpus


def permitted(model: EchoModel, corpus: dict[int, str]) -> tuple[set[int], set[str]]:
    """The auditor's own reconstruction: excluded ids and texts from the screen prompts and answers alone."""
    out_ids = set()
    for call in model.calls:
        if call["kind"] != "screen":
            continue
        shown = {int(n): text for n, text in LINE.findall(call["prompt"])}
        for n in call["answer"]["unsafe_lines"]:
            out_ids |= {i for i, t in corpus.items() if t.strip()[:300] == shown[n]}
    return out_ids, {corpus[i] for i in out_ids}


@requires_db
class ScreenAuditTest(unittest.IsolatedAsyncioTestCase):
    async def audit(self, layout: str) -> None:
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                corpus = await synthetic_server(conn)
                model = EchoModel()
                with tempfile.TemporaryDirectory() as d:
                    root = Path(d) / "observer"
                    issue = await OI.build(conn, model, WEEK, TZ, root, layout=layout)
                    out_ids, out_texts = permitted(model, corpus)
                    published = (root / WEEK / "discord.md").read_text()

        reacted = next(i for i, t in corpus.items() if "ZEBRASECRET" in t)
        quux = next(i for i, t in corpus.items() if "QUUXSECRET" in t)
        # both mechanisms are exercised: the reacted message was excluded under a context number that is not its
        # number among the fact's own lines, and the conversation line was excluded inside the incident
        self.assertEqual(out_ids, {reacted, quux})
        fact = next(c for c in issue["candidates"] if reacted in [l["id"] for l in c["lines"]] and c["kind"] != "incident")
        own_n = next(l["n"] for l in fact["lines"] if l["id"] == reacted)
        screen_prompt = next(c["prompt"] for c in model.calls if c["kind"] == "screen" and "ZEBRASECRET" in c["prompt"]
                             and "QUUXSECRET" not in c["prompt"])
        context_n = next(int(n) for n, t in LINE.findall(screen_prompt) if "ZEBRASECRET" in t)
        self.assertNotEqual(own_n, context_n)

        later = [c for c in model.calls if c["kind"] != "screen"]
        self.assertTrue(later, "nothing ran after the screen")
        for call in later:                                  # no later stage read excluded or derived text
            self.assertIsNone(MARK.search(call["prompt"]), call["kind"])
            for t in out_texts:
                self.assertNotIn(t, call["prompt"], call["kind"])
        for card in issue.get("cards", []):                 # quotations, observations, evidence
            self.assertIsNone(MARK.search(card["text"] + card.get("title", "")))
            self.assertFalse({l["id"] for l in card["lines"]} & out_ids)
        for s in issue["text"]["sections"]:
            self.assertIsNone(MARK.search(s.get("heading", "") + s.get("body", "")))
        self.assertIsNone(MARK.search(issue["text"].get("headline", "")))
        self.assertIsNone(MARK.search(published))
        if layout == "minimal":
            self.assertTrue(any(c["kind"] == "discover" for c in later))
        else:
            self.assertTrue(any(c["kind"] == "write" for c in later))

    async def test_minimal_layout(self) -> None:
        await self.audit("minimal")

    async def test_sections_layout(self) -> None:
        await self.audit("sections")


class DissentPolicyTest(unittest.TestCase):
    def rec(self, *reps, cats=()):
        return {"publishable": True, "categories": list(cats), "unsafe_ids": [1], "repeats": [
            {"publishable": p, "categories": list(c), "unsafe_ids": list(u)} for p, c, u in reps]}

    def test_severe_dissent_excludes(self) -> None:
        sc = ED.dissent(self.rec((False, ["grief"], []), (True, [], [])))
        self.assertFalse(sc["publishable"])
        self.assertEqual(sc["dissent"]["kind"], "severe")
        self.assertIn("grief", sc["categories"])
        self.assertIn("repeat screens dissented", ED.sensitive_reason(sc))

    def test_editorial_dissent_is_kept_and_recorded(self) -> None:
        sc = ED.dissent(self.rec((False, ["conflict_between_members"], []), (True, [], [])))
        self.assertTrue(sc["publishable"])
        self.assertEqual(sc["dissent"], {"kind": "editorial", "runs": 1, "of": 2,
                                         "categories": ["conflict_between_members"]})

    def test_severe_lines_are_added(self) -> None:
        sc = ED.dissent(self.rec((True, ["health"], [1, 7]), (True, [], [])))
        self.assertTrue(sc["publishable"])
        self.assertEqual(sc["unsafe_ids"], [1, 7])
        self.assertEqual(sc["dissent"]["kind"], "severe lines")

    def test_agreement_records_nothing(self) -> None:
        self.assertNotIn("dissent", ED.dissent(self.rec((True, [], [1]), (True, [], []))))

    def test_screen_runs_repeats_only_for_publishable(self) -> None:
        class M:
            calls = 0

            async def json(self, prompt, schema, temperature=None, **_):
                M.calls += 1
                if "nothing" in prompt:
                    return {"publishable": False, "categories": ["grief"], "unsafe_lines": [], "reason": "s"}
                if temperature:
                    return {"publishable": False, "categories": ["health"], "unsafe_lines": [], "reason": "s"}
                return {"publishable": True, "categories": [], "unsafe_lines": [], "reason": "s"}
        line = lambda t: [{"n": 1, "id": 5, "author": "ann", "at": "", "text": t}]
        a = ED.Candidate("a", "incident", {}, "", [], [5], [], line("fine"))
        b = ED.Candidate("b", "incident", {}, "", [], [5], [], line("nothing here"))
        asyncio.run(ED.screen(M(), [a, b], lambda c: c.lines))
        self.assertEqual(M.calls, 1 + ED.SCREEN_REPEATS + 1)
        self.assertFalse(a.screen["publishable"])               # both repeats dissented on a severe category
        self.assertEqual(a.screen["dissent"]["kind"], "severe")
        self.assertNotIn("repeats", b.screen)


if __name__ == "__main__":
    unittest.main()
