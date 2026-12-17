"""Spec 2, section 6.4 (revised 2026-12-17): relation candidates, the judge's grounding rule and corrections that
suppress relations. Messages, vectors and the judge are synthetic (tag-based fake encoder, scripted judge)."""
import unittest
from datetime import UTC, datetime, timedelta

from panoptibot.analysis import relations as R
from panoptibot.analysis.assign import Msg
from dbtest import requires_db
from test_analysis_derive import encode
from test_analysis_pipeline import ANN, BEN, PipelineFixture, TagModel, rows

T = datetime(2026, 12, 1, tzinfo=UTC)
H = timedelta(hours=1)


def conv(cid, start_h, authors, centroid, container=100):
    return R.ConvInfo(cid, container, T + start_h * H, T + (start_h + 1) * H, frozenset(authors), centroid)


def msgs(ids, container=100):
    return [Msg(i, container, 10, "ann", T, f"m{i}") for i in ids]


class CandidateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.c = encode(["a: x", "a: y", "b: x", "c: x", "d: x", "e: x"])
        self.mu = self.c.mean(0)

    def test_similar_content_is_a_candidate_shared_people_alone_are_not(self) -> None:
        convs = [conv(1, 0, {1}, self.c[0]), conv(2, 3, {1, 2}, self.c[1]),     # same topic, shared author
                 conv(3, 4, {1}, self.c[2]), conv(4, 5, {1}, self.c[3]),         # shared author, other topics
                 conv(5, 6, {5}, self.c[4])]
        got = R.candidates(convs, self.mu, {1, 2, 3, 4, 5})
        self.assertEqual([(c.a, c.b) for c in got], [(1, 2)])
        self.assertEqual(got[0].via, ("similarity", "participants"))
        self.assertEqual(R.candidates(convs, self.mu, {5}), [])                 # untouched pairs are left alone

    def test_reply_pairs_always_kept_and_caps_apply(self) -> None:
        convs = [conv(1, 0, {1}, self.c[0])] + [conv(k, k, {1}, self.c[1]) for k in range(2, 7)] \
            + [conv(7, 8, {8}, self.c[5])] + [conv(k, 9, {k}, self.c[k - 6]) for k in (8, 9, 10)]
        got = R.candidates(convs, self.mu, {1}, replied={frozenset((1, 7))})
        pairs = [(c.a, c.b) for c in got]
        self.assertEqual(pairs[0], (1, 7))                                       # unrelated content, but a reply
        self.assertEqual(got[0].via, ("reply",))
        self.assertEqual(len([p for p in pairs if 1 in p]), R.CANDIDATES_PER_CONVERSATION + 1)

    def test_participant_candidates_need_overlap_and_a_bounded_gap(self) -> None:
        mid = self.c[0] * 0.5 + self.c[1] * 0.5
        convs = [conv(1, 0, {1}, self.c[0]), conv(2, 2, {1}, mid), conv(3, 24 * 10, {1}, mid),
                 conv(4, 1, {7}, self.c[3]), conv(5, 1, {6}, self.c[4])]
        got = {(c.a, c.b): c.via for c in R.candidates(convs, self.mu, {1})}
        self.assertIn("participants", got.get((1, 2), ()))
        self.assertNotIn("participants", got.get((1, 3), ()))                    # ten days later


class VerdictTest(unittest.TestCase):
    def test_grounding(self) -> None:
        a, b = msgs([1, 2]), msgs([5, 6])
        kind, j = R.verdict({"relation": "continues", "evidence_a": [2], "evidence_b": [1, 9],
                             "confidence": "high"}, a, b, ["participants"])
        self.assertEqual((kind, j["evidence_a"], j["evidence_b"], j["confidence"]), ("continues", [2], [5], "high"))
        ungrounded = {"relation": "continues", "evidence_a": [], "evidence_b": [1], "confidence": "high"}
        self.assertEqual(R.verdict(ungrounded, a, b, ["participants"])[0], None)
        kind, j = R.verdict(ungrounded, a, b, ["similarity"])
        self.assertEqual((kind, j["ungrounded"]), ("similar", True))
        none = {"relation": "none", "evidence_a": [], "evidence_b": [], "confidence": "medium"}
        self.assertEqual(R.verdict(none, a, b, ["reply"])[0], None)
        self.assertEqual(R.verdict(None, a, b, ["similarity"]), ("similar", {"judged": "invalid"}))


class Judge:
    def __init__(self, answer: dict) -> None:
        self.answer, self.prompts = answer, []

    async def json(self, prompt, schema, *, think, max_tokens, temperature=0.0):
        self.prompts.append(prompt)
        return self.answer


class SplitByGap(TagModel):
    """Joins a dialogue only when its last message is less than 30 minutes before the target and has the same tag."""

    async def json(self, prompt, schema, *, think, max_tokens):
        import json as _json
        target = _json.loads(prompt.split("## Target utterance\n", 1)[1].split("\n\n## Subsequent", 1)[0])
        dialogues = _json.loads(prompt.split("## Previous dialogues\n", 1)[1].split("\n\n## ", 1)[0])
        for d in dialogues:
            last = d["utterances"][-1]
            if (datetime.fromisoformat(target["timestamp"]) - datetime.fromisoformat(last["timestamp"])
                    < timedelta(minutes=30) and last["message"].split(":")[0] == target["message"].split(":")[0]):
                return {"is_new_dialogue": False, "dialogue_id": d["dialogue_id"], "reason": ""}
        return {"is_new_dialogue": True, "dialogue_id": "", "reason": ""}


@requires_db
class RelationDbTest(PipelineFixture):
    async def setup_conversations(self) -> int:
        for mid, text, who, reply in ((1, "a: x", ANN, None), (2, "a: y", ANN, None), (3, "a: z", ANN, None),
                                      (100, "b: x", BEN, None), (101, "b: y", BEN, None), (102, "b: z", BEN, None),
                                      (300, "a: again", ANN, 2), (301, "a: more", ANN, None),
                                      (302, "a: end", ANN, None)):
            await self.post(mid, text, who, reply_to=reply)
        run_id, _, _ = await self.run_stream(SplitByGap())
        return run_id

    async def test_candidates_judged_with_evidence_and_unrelate_suppresses(self) -> None:
        from panoptibot.analysis import derive as D
        run_id = await self.setup_conversations()
        # the assigner placed reply 300 outside its parent's conversation: replies are not merged by rule
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.reply_links"
                                               " WHERE conversation_id <> parent_conversation_id"), [(1,)])
        self.assertEqual(await rows(self.conn, "SELECT flags FROM analysis.assignments WHERE message_id = 300"),
                         [(["reply_elsewhere"],)])
        touched = await D.touched_conversations(self.conn)
        stats = await R.write_candidates(self.conn, encode, run_id, touched)
        self.assertEqual(stats["relation_candidates"], 1)                       # b shares nothing with a or c
        (ev,), = await rows(self.conn, "SELECT evidence FROM analysis.relations WHERE kind = 'candidate'")
        self.assertEqual(ev["via"], ["reply", "similarity", "participants"])
        self.assertIn(2, ev["shown_a"])                                          # both ends of the reply are shown
        self.assertIn(300, ev["shown_b"])
        judge = Judge({"relation": "continues", "evidence_a": [1], "evidence_b": [1], "confidence": "medium"})
        stats = await R.judge_relations(self.conn, judge, run_id)
        self.assertEqual(stats, {"relations_judged": 1, "relations_ungrounded": 0, "relations_continues": 1})
        self.assertIn("[A1]", judge.prompts[0])
        self.assertNotIn("[A0]", judge.prompts[0])
        self.assertEqual(await rows(self.conn, "SELECT kind, evidence->>'confidence' FROM analysis.relations"),
                         [("continues", "medium")])
        # an admin's unrelate keeps this pair from being related again
        await self.admin.execute("INSERT INTO analysis.corrections (op, args, status, origin) VALUES"
                                 " ('unrelate', '{\"a\": 1, \"b\": 300}', 'accepted', 'admin')")
        self.assertEqual(await R.write_candidates(self.conn, encode, run_id, touched), {})
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.relations"), [(0,)])

    async def test_judge_none_keeps_similarity_or_nothing(self) -> None:
        from panoptibot.analysis import derive as D
        run_id = await self.setup_conversations()
        await R.write_candidates(self.conn, encode, run_id, await D.touched_conversations(self.conn))
        stats = await R.judge_relations(self.conn, Judge({"relation": "none", "evidence_a": [], "evidence_b": [],
                                                          "confidence": "high"}), run_id)
        self.assertEqual(stats["relations_similar"], 1)
        self.assertEqual(await rows(self.conn, "SELECT kind, evidence->>'judged' FROM analysis.relations"),
                         [("similar", "none")])


if __name__ == "__main__":
    unittest.main()
