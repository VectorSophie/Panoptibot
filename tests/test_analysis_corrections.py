"""Spec 2, section 7 and the stage 3 exit: an accepted correction survives a rerun and a rebuild, and the
observations it touched are unchanged. Messages and the model are synthetic (the tag model from the pipeline tests:
messages with the same leading tag form one conversation)."""
import unittest
from datetime import UTC, datetime

import psycopg

from panoptibot.analysis import corrections as C
from panoptibot.analysis import pipeline as P
from panoptibot.analysis import store as S
from dbtest import requires_db
from factories import CHANNEL
from test_analysis_pipeline import ANN, BEN, PipelineFixture, TagModel, rows

EPOCH = datetime.min.replace(tzinfo=UTC)


class ParseTest(unittest.TestCase):
    def test_ids_and_links(self) -> None:
        link = "https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333"
        self.assertEqual(C.message_ids(f"444444444444444444, {link} 444444444444444444"),
                         [444444444444444444, 333333333333333333])
        with self.assertRaises(C.CorrectionError):
            C.message_ids("hello")


@requires_db
class CorrectionTest(PipelineFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for mid, text, who in ((1, "a: one", ANN), (2, "b: one", BEN), (3, "a: two", ANN), (4, "b: two", BEN),
                               (5, "a: three", ANN), (6, "b: three", BEN)):
            await self.post(mid, text, who)
        await self.run_stream(TagModel())
        self.observed = await self.observations()

    async def observations(self):
        return await rows(self.admin, "SELECT id, content, reply_to_id, channel_id, author_id FROM messages ORDER BY id")

    async def membership(self) -> list[set[int]]:
        return sorted(((await self.groups()).values()), key=min)

    async def rebuild(self, model=None) -> None:
        run_id = await S.begin_run(self.conn, "rebuild", config={})
        await P.rebuild(self.conn, model or TagModel(), run_id, CHANNEL.id, EPOCH, datetime.now(UTC), P.Tally())

    async def reapply(self) -> dict:
        (out,), = await rows(self.conn, "SELECT analysis.reapply_corrections()")
        return out

    async def test_merge_survives_rerun_and_rebuild(self) -> None:
        self.assertEqual(await self.membership(), [{1, 3, 5}, {2, 4, 6}])
        before = await rows(self.conn, "SELECT conversation_id FROM analysis.assignments WHERE message_id IN (1, 2)"
                                       " ORDER BY message_id")
        cid, outcome = await C.create(self.admin, "merge", {"a": 1, "b": 2}, author_id=ANN.id)
        self.assertEqual(outcome, "applied")
        self.assertEqual(await self.membership(), [{1, 2, 3, 4, 5, 6}])
        self.assertEqual(await rows(self.conn, "SELECT conversation_id, predecessor_id, kind, correction_id"
                                               " FROM analysis.lineage"), [(before[0][0], before[1][0], "merge", cid)])
        self.assertEqual(await rows(self.conn, "SELECT status FROM analysis.conversations ORDER BY id"),
                         [("active",), ("retired",)])
        await self.rebuild()                                       # the model alone would split them again
        await self.post(7, "c: new", ANN)
        await self.run_stream(TagModel())                          # an incremental rerun
        self.assertEqual(await self.reapply(), {"noop": 1})
        self.assertEqual(await self.membership(), [{1, 2, 3, 4, 5, 6}, {7}])
        self.assertEqual((await self.observations())[:6], self.observed)

    async def test_split_survives_rebuild_by_a_model_that_merges_everything(self) -> None:
        cid, outcome = await C.create(self.admin, "merge", {"a": 1, "b": 2}, author_id=ANN.id)
        cid2, outcome = await C.create(self.admin, "split", {"member": 1, "leaving": [4, 6]}, author_id=ANN.id)
        self.assertEqual(outcome, "applied")
        self.assertEqual(await self.membership(), [{1, 2, 3, 5}, {4, 6}])
        await self.rebuild(TagModel(merge_all=True))
        self.assertEqual(await self.membership(), [{1, 2, 3, 5}, {4, 6}])
        self.assertEqual(await self.reapply(), {"noop": 2})
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.assignments WHERE pinned_by = %s", cid2),
                         [(6,)])
        self.assertEqual(await self.observations(), self.observed)

    async def test_move_retires_an_emptied_conversation(self) -> None:
        await C.create(self.admin, "move", {"messages": [2, 4, 6], "target": 1}, author_id=ANN.id)
        self.assertEqual(await self.membership(), [{1, 2, 3, 4, 5, 6}])
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.conversations WHERE status = 'retired'"),
                         [(1,)])
        await self.rebuild()
        self.assertEqual(await self.membership(), [{1, 2, 3, 4, 5, 6}])

    async def test_relate_and_unrelate_follow_messages_across_a_rebuild(self) -> None:
        cid, _ = await C.create(self.admin, "relate", {"a": 2, "b": 1, "kind": "references"}, author_id=ANN.id)
        pair = await rows(self.conn, "SELECT a_id, b_id, kind, origin FROM analysis.relations")
        self.assertEqual(len(pair), 1)
        self.assertEqual(pair[0][2:], ("references", "correction"))
        # a rebuild that moves message 2 out of its conversation: the relation follows the message on reapply
        await self.admin.execute("UPDATE analysis.assignments SET pinned_by = NULL")
        await self.rebuild(TagModel(merge_all=True))
        self.assertEqual(await self.reapply(), {"noop": 1})       # now one conversation: nothing to relate
        await self.rebuild()
        self.assertEqual(await self.reapply(), {"applied": 1})
        a, b = (await rows(self.conn, "SELECT conversation_id FROM analysis.assignments WHERE message_id IN (1, 2)"
                                      " ORDER BY message_id"))
        self.assertEqual(await rows(self.conn, "SELECT a_id, b_id FROM analysis.relations"), [(a[0], b[0])])
        await C.create(self.admin, "unrelate", {"a": 1, "b": 2}, author_id=ANN.id)
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.relations"), [(0,)])

    async def test_keep_records_size_and_obsolete_when_messages_are_gone(self) -> None:
        cid, _ = await C.create(self.admin, "keep", {"member": 1}, author_id=ANN.id)
        self.assertEqual(await rows(self.conn, "SELECT coherent_by, coherent_size FROM analysis.conversations"
                                               " WHERE coherent_by IS NOT NULL"), [(cid, 3)])
        for mid in (1, 3, 5):
            await self.admin.execute("UPDATE messages SET deleted_at = now(), content = NULL, raw = NULL,"
                                     " content_state = 'deleted' WHERE id = %s", (mid,))
        self.assertEqual(await self.reapply(), {"obsolete": 1})

    async def test_proposals_need_an_admin_and_invalid_requests_are_refused(self) -> None:
        # the GPU-host role may propose but not accept: its rows are proposals and apply_correction ignores them
        (pid,), = await rows(self.conn, "INSERT INTO analysis.corrections (op, args) VALUES"
                                        " ('merge', '{\"a\": 1, \"b\": 2}') RETURNING id")
        self.assertEqual(await rows(self.conn, "SELECT analysis.apply_correction(%s)", pid), [("not_accepted",)])
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            await self.conn.execute("UPDATE analysis.corrections SET status = 'accepted' WHERE id = %s", (pid,))
        cards, total = await C.pending(self.admin)
        self.assertEqual((total, cards[0].op), (1, "merge"))
        self.assertIn("merge two fragments", C.render(cards[0], 1))
        self.assertEqual(await C.decide(self.admin, pid, True, admin_id=ANN.id), "applied")
        self.assertEqual(await self.membership(), [{1, 2, 3, 4, 5, 6}])
        with self.assertRaises(C.CorrectionError):
            await C.decide(self.admin, pid, False, admin_id=ANN.id)       # already decided
        with self.assertRaises(C.CorrectionError):
            await C.create(self.admin, "merge", {"a": 1, "b": 3}, author_id=ANN.id)   # same conversation
        with self.assertRaises(C.CorrectionError):
            await C.create(self.admin, "relate", {"a": 1, "b": 99, "kind": "continues"}, author_id=ANN.id)
        with self.assertRaises(C.CorrectionError):
            await C.create(self.admin, "split", {"member": 1, "leaving": [1]}, author_id=ANN.id)


if __name__ == "__main__":
    unittest.main()
