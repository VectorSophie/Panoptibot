"""The production assigner on synthetic messages with a scripted model (no LLM, no database)."""
import asyncio
import json
import re
import unittest
from datetime import UTC, datetime, timedelta

from panoptibot.analysis import assign as A
from panoptibot.analysis.assign import Msg, State

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
NAMES = {1: "ann", 2: "ben", 3: "cat"}


def msg(i: int, author: int, text: str = "a message", minutes: float | None = None, **kw) -> Msg:
    return Msg(id=i, container_id=9, author_id=author, author_name=NAMES[author],
               at=T0 + timedelta(minutes=i if minutes is None else minutes), text=text, **kw)


class Scripted:
    """Answers with the next scripted reply; a callable reply receives (prompt, labels-in-prompt)."""

    def __init__(self, *replies) -> None:
        self.replies, self.prompts = list(replies), []

    async def json(self, prompt, schema, *, think, max_tokens):
        self.prompts.append(prompt)
        r = self.replies.pop(0)
        return r(prompt) if callable(r) else r


def labels_in(prompt: str) -> list[str]:
    return prompt.split("## Candidate dialogue IDs\n", 1)[1].split("\n\n", 1)[0].split("\n")


def run(coro):
    return asyncio.run(coro)


class AssignTest(unittest.TestCase):
    def test_new_then_join_by_label(self) -> None:
        s = State()
        d1 = run(A.assign(Scripted({"is_new_dialogue": True, "dialogue_id": "", "reason": "starts"}), s, msg(1, 1), [], NAMES))
        self.assertEqual((d1.decision, d1.conversation), ("new", -1))
        model = Scripted(lambda p: {"is_new_dialogue": False, "dialogue_id": labels_in(p)[0], "reason": "x" * 300})
        d2 = run(A.assign(model, s, msg(2, 2, reply_to_id=1), [msg(3, 3)], NAMES))
        self.assertEqual((d2.decision, d2.conversation, d2.flags), ("join", -1, []))
        self.assertEqual(len(d2.reason), A.REASON_MAX)
        p = model.prompts[0]
        self.assertIn('"replies_to_utterance_id": 1', p)           # local numbering, chronological
        self.assertIn("## Subsequent utterances", p)
        self.assertNotIn("## Earlier dialogues", p)
        self.assertTrue(p.startswith(A.INSTRUCTION))

    def test_ambient_seed_flips_to_new_when_joined(self) -> None:
        s = State()
        d1 = run(A.assign(Scripted({"is_new_dialogue": True, "dialogue_id": "", "reason": ""}), s, msg(1, 1, "lol"), [], NAMES))
        self.assertEqual(d1.decision, "ambient")
        d2 = run(A.assign(Scripted(lambda p: {"is_new_dialogue": False, "dialogue_id": labels_in(p)[0], "reason": ""}),
                          s, msg(2, 2, "why is that funny"), [], NAMES))
        self.assertEqual(d2.seed_no_longer_ambient, 1)
        self.assertTrue(A.is_ambient(msg(5, 1, "", has_media=True)))
        self.assertFalse(A.is_ambient(msg(5, 1, "an actual sentence")))

    def test_invalid_answers_retry_then_start_new_with_flag(self) -> None:
        s = State()
        s.add(msg(1, 1), 7)
        model = Scripted(None, {"is_new_dialogue": False, "dialogue_id": "999", "reason": ""},
                         *[None] * (A.RETRIES - 2))
        d = run(A.assign(model, s, msg(2, 2), [], NAMES))
        self.assertEqual((d.decision, d.flags, d.evidence["retries"], d.evidence["valid"]),
                         ("new", ["schema_retry"], A.RETRIES, False))
        self.assertTrue(model.prompts[1].endswith(A.RETRY_WARNING))

    def test_reply_parent_outside_window_is_offered_and_flagged_when_not_chosen(self) -> None:
        s = State()
        parent = msg(1, 1, "the original question", minutes=0)
        s.add(parent, 50)
        for i in range(2, 2 + A.MAX_PER_DIALOGUE):   # the parent's conversation grows past the render cap
            s.add(msg(i, 1, minutes=i), 50)
        for i in range(100, 100 + A.W_PREV):         # then the window fills with another conversation
            s.add(msg(i, 2, minutes=i), 60)
        target = msg(200, 3, "yes", minutes=200, reply_to_id=1)
        model = Scripted(lambda p: {"is_new_dialogue": False, "dialogue_id": labels_in(p)[0], "reason": ""})
        d = run(A.assign(model, s, target, [], NAMES, parent=parent))
        p = model.prompts[0]
        self.assertIn(A.EARLIER.strip(), p)
        earlier = json.loads(p.rsplit("## Earlier dialogues\n", 1)[1].split("\n\n## Target", 1)[0])
        self.assertEqual(len(earlier), 1)
        self.assertIn("the original question", [u["message"] for u in earlier[0]["utterances"]])
        self.assertEqual(len(earlier[0]["utterances"]), A.MAX_PER_DIALOGUE)
        self.assertEqual(d.conversation, 60)                       # chose the window conversation
        self.assertEqual(d.flags, ["reply_elsewhere"])
        self.assertEqual(d.evidence["earlier"], [{"conversation": 50, "via": ["reply", "recency"]}])

    def test_memory_ranks_participation_and_recency_within_seven_days(self) -> None:
        s = State()
        s.add(msg(1, 3, minutes=0), 10)                     # cat took part, oldest
        s.add(msg(2, 1, minutes=60), 11)                    # most recent, without cat
        s.add(msg(3, 3, minutes=30), 12)                    # cat's most recent participation
        s.add(msg(4, 3, minutes=-60 * 24 * 8), 13)          # older than seven days
        target = msg(5, 3, minutes=120)
        self.assertEqual(A.memory(s, target, window=set()), [(12, ["participant"]), (11, ["recency"])])
        self.assertEqual(A.memory(s, target, window={11, 12}), [(10, ["participant", "recency"])])

    def test_pinned_message_keeps_its_conversation_without_a_call(self) -> None:
        s = State(pinned={1: 42})
        d = run(A.assign(Scripted(), s, msg(1, 1), [], NAMES))
        self.assertEqual((d.conversation, d.evidence), (42, {"pinned": True}))

    def test_system_messages_and_mentions_render(self) -> None:
        s = State()
        model = Scripted({"is_new_dialogue": True, "dialogue_id": "", "reason": ""})
        run(A.assign(model, s, msg(1, 1, "joined", system=True, mention_ids=(2, 99)), [], NAMES))
        self.assertIn('"speaker": "system_message"', model.prompts[0])
        self.assertIn('"message": "=== joined"', model.prompts[0])
        self.assertTrue(re.search(r'"mentions": \[\s*"ben",\s*"someone"\s*\]', model.prompts[0]))


if __name__ == "__main__":
    unittest.main()
