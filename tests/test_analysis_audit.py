"""Spec 2, sections 6.7 and 7: the independent audit proposes splits and merges and changes nothing by itself.
Messages and the judge are synthetic: the fake judge calls two excerpts separate when their leading tags differ."""
import json
import unittest
from unittest import mock

from panoptibot.analysis import audit as AU
from panoptibot.analysis import corrections as C
from dbtest import requires_db
from test_analysis_pipeline import ANN, BEN, PipelineFixture, TagModel, rows


class BoundaryTest(unittest.TestCase):
    def test_subtopics_or_thirds(self) -> None:
        ids = list(range(1, 31))
        got = AU.boundaries(ids, [list(range(1, 11)), list(range(11, 21)), [21, 22]])   # the last is too small
        self.assertEqual(got, [(list(range(3, 11)), list(range(11, 19)), list(range(11, 21)))])
        thirds = AU.boundaries(ids, [])
        self.assertEqual([(a[0], b[0], len(moving)) for a, b, moving in thirds], [(3, 11, 20), (13, 21, 10)])


class ContextTest(unittest.TestCase):
    def test_window_around_the_cut_with_reply_numbers(self) -> None:
        from datetime import UTC, datetime, timedelta
        from panoptibot.analysis.assign import Msg
        ms = [Msg(i, 1, 10, "ann", datetime(2026, 3, 2, tzinfo=UTC) + timedelta(minutes=i), f"m{i}",
                  reply_to_id=i - 1 if i == 21 else None) for i in range(1, 41)]
        a, b = AU.around(ms, 21)
        self.assertEqual(([m.id for m in a][0], len(a), [m.id for m in b][0], len(b)), (5, 16, 21, 16))
        shown = json.loads(AU.contiguous(a + b))
        self.assertEqual(shown[16]["reply_to"], 16)          # message 21 replies to 20, the 16th shown
        self.assertIn("nothing was posted in between", AU.CONTIGUOUS_PROMPT)
        self.assertNotIn("not shown", AU.CONTIGUOUS_PROMPT)


class TagJudge:
    def __init__(self) -> None:
        self.calls = 0

    async def json(self, prompt, schema, *, think, max_tokens, temperature=0.0):
        self.calls += 1
        self.last = prompt
        a = json.loads(prompt.split("# Excerpt A\n", 1)[1].split("\n\n# Excerpt B", 1)[0])
        b = json.loads(prompt.split("# Excerpt B\n", 1)[1].split("\n\nReturn JSON", 1)[0])
        tags = lambda xs: {x["message"].split(":")[0] for x in xs}  # noqa: E731
        same = tags(a) == tags(b)
        return {"same_conversation": same, "relation": "continuation" if same else "separate",
                "reason": "synthetic"}


@requires_db
class AuditDbTest(PipelineFixture):
    async def test_over_merged_conversation_gets_split_proposals_and_nothing_changes(self) -> None:
        for mid in range(1, 25):
            await self.post(mid, f"{'a' if mid <= 12 else 'b'}: m{mid}", ANN if mid % 2 else BEN)
        run_id, _, _ = await self.run_stream(TagModel(merge_all=True))
        before = await self.groups()
        with mock.patch.object(AU, "AUDIT_MIN", 12):
            judge = TagJudge()
            stats = await AU.audit(self.conn, judge, "fake-judge", run_id)
            self.assertEqual((stats["audit_over_merged"], stats["proposals_split"]), (1, 2))
            self.assertIn("nothing was posted in between", judge.last)       # coherence is judged in context
            self.assertEqual(await self.groups(), before)                   # proposals only
            self.assertEqual(await AU.due_coherence(self.conn), [])         # not again while proposals are open
            cards, total = await C.pending(self.admin)
            self.assertEqual(total, 2)
            self.assertIn("split 16 of 24", C.render(cards[0], 1))
            self.assertEqual(await C.decide(self.admin, cards[1].id, True, admin_id=ANN.id), "applied")
            await C.decide(self.admin, cards[0].id, False, admin_id=ANN.id)
            self.assertEqual(sorted(map(len, (await self.groups()).values())), [8, 16])
            self.assertEqual(await AU.due_coherence(self.conn), [])         # smaller than when audited
        self.assertEqual(await rows(self.conn, "SELECT verdict, split_points, size FROM analysis.audits"),
                         [("over_merged", [9, 17], 24)])

    async def test_fragments_get_merge_proposals(self) -> None:
        for mid in (1, 2, 3):
            await self.post(mid, f"a: m{mid}")
        for mid in (40, 41, 42):
            await self.post(mid, f"a: m{mid}")
        run_id, _, _ = await self.run_stream(SplitAt(40))
        (a, b), = await rows(self.conn, "SELECT min(conversation_id), max(conversation_id) FROM analysis.assignments")
        await self.conn.execute("INSERT INTO analysis.relations (a_id, b_id, kind, evidence, origin, run_id)"
                                " VALUES (%s, %s, 'continues', '{\"gap_s\": 2220}', 'run', %s)", (a, b, run_id))
        stats = await AU.audit(self.conn, TagJudge(), "fake-judge", run_id)
        self.assertEqual((stats["audit_fragmented"], stats["proposals_merge"]), (1, 1))
        self.assertEqual(await AU.due_fragments(self.conn), [])
        self.assertEqual(await rows(self.conn, "SELECT op, args, status FROM analysis.corrections"),
                         [("merge", {"a": 1, "b": 40}, "proposed")])


class SplitAt(TagModel):
    def __init__(self, at: int) -> None:
        super().__init__()
        self.at, self.n = at, 0

    async def json(self, prompt, schema, *, think, max_tokens):
        """Message `at` starts a new conversation and later messages join it; earlier ones go by tag."""
        target = json.loads(prompt.split("## Target utterance\n", 1)[1].split("\n\n## Subsequent", 1)[0])
        n = int(target["message"].rsplit("m", 1)[1])
        if n == self.at:
            return {"is_new_dialogue": True, "dialogue_id": "", "reason": ""}
        if n > self.at:
            dialogues = json.loads(prompt.split("## Previous dialogues\n", 1)[1].split("\n\n## ", 1)[0])
            d = next(d for d in dialogues if any(u["message"] == f"a: m{self.at}" for u in d["utterances"]))
            return {"is_new_dialogue": False, "dialogue_id": d["dialogue_id"], "reason": ""}
        return await super().json(prompt, schema, think=think, max_tokens=max_tokens)


if __name__ == "__main__":
    unittest.main()
