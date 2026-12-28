"""Spec 2, section 8: /recall groups hits by current conversation, quotes live from v_messages (so deleted messages
never appear), lists related conversations, and says when a dependency is down. Messages, vectors and search hits
are synthetic; Qdrant and the embedding endpoint are stubbed."""
import asyncio
import unittest
from unittest import mock

from panoptibot.analysis import recall as R
from panoptibot.commands import recall as recall_cmd
from dbtest import requires_db
from test_analysis_pipeline import ANN, BEN, PipelineFixture, TagModel


class UnavailableTest(unittest.TestCase):
    def test_unreachable_endpoint(self) -> None:
        with self.assertRaises(R.Unavailable):
            asyncio.run(R.embed_query("http://127.0.0.1:9", "t", "q"))
        with self.assertRaises(R.Unavailable):
            R.search("http://127.0.0.1:9", "k", [0.0], None, None, None)


class HintsTest(unittest.TestCase):
    def test_names_and_dates(self) -> None:
        from datetime import UTC, datetime
        now = datetime(2026, 12, 27, tzinfo=UTC)
        h = R.hints("that thing ann and bennett said in early December", ["ann", "bennett", "cyd"], now)
        self.assertEqual((h.people, h.after.date().isoformat(), h.before.date().isoformat()),
                         (["ann", "bennett"], "2026-12-01", "2026-12-14"))
        self.assertFalse(R.hints("the soup argument", ["ann", "bennett"], now))
        self.assertEqual(R.hints("benn, a couple of weeks ago", ["ann", "bennett"], now).people, ["bennett"])
        self.assertEqual(R.hints("in march", ["ann"], now).after.year, 2026)          # a past March, not next year
        self.assertIsNone(R.hints("something ann may have said", ["ann"], now).after)  # the verb
        self.assertEqual(R.hints("back in may", ["ann"], now).after.month, 5)


@requires_db
class RecallDbTest(PipelineFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for mid, text, who, reply in ((1, "a: one", ANN, None), (2, "a: two", BEN, None), (3, "a: three", ANN, None),
                                      (4, "b: one", BEN, None), (5, "b: two", BEN, 2)):
            await self.post(mid, text, who, reply_to=reply)
        await self.run_stream(TagModel())

    async def recall(self, hits, granularity="conversation"):
        with mock.patch.object(R, "search", return_value=hits):
            return await R.recall(self.admin, [0.0], "q", "k", granularity, None, None, None)

    async def test_cards_group_quote_and_relate(self) -> None:
        cards = await self.recall([(2, 0.9), (5, 0.8), (1, 0.7)])
        self.assertEqual([(c.size, c.participants) for c in cards], [(3, 2), (2, 1)])
        a = cards[0]
        self.assertEqual([[line.id for line in q] for q in a.quotes], [[1, 2, 3]])   # adjacent hits merge: no repeats
        self.assertEqual([[line.hit for line in q] for q in a.quotes], [[True, True, False]])
        self.assertEqual([how for how, *_ in a.related], ["replies"])            # 5 replies to 2 across conversations
        self.assertIsNone(a.title)                                               # untitled while text is stale
        embed = recall_cmd.render(a, 1)
        self.assertEqual(embed.title, "untitled")
        self.assertIn("https://discord.com/channels/1/", embed.description)
        self.assertIn("> **ann**: a: one", embed.description)

    async def test_hints_narrow_to_the_named_people_or_fall_back(self) -> None:
        hint = R.Hints(people=["ann"], after=None, before=None)
        with mock.patch.object(R, "search", return_value=[(2, 0.9), (5, 0.8), (1, 0.7)]):
            cards = await R.recall(self.admin, [0.0], "q", "k", "conversation", None, None, None, hint)
        self.assertEqual([c.size for c in cards], [3])                          # only the conversation ann is in
        self.assertTrue(hint.applied)
        from datetime import UTC, datetime
        hint = R.Hints(people=["ann"], after=datetime(2099, 1, 1, tzinfo=UTC), before=None)
        with mock.patch.object(R, "search", return_value=[(2, 0.9), (5, 0.8)]):
            cards = await R.recall(self.admin, [0.0], "q", "k", "conversation", None, None, None, hint)
        self.assertEqual(len(cards), 2)                                          # nothing matched: unnarrowed
        self.assertFalse(hint.applied)

    async def test_no_message_twice_and_coverage_within_bounds(self) -> None:
        for mid in range(6, 16):
            await self.post(mid, f"a: more {mid}", ANN)
        await self.run_stream(TagModel())
        cards = await self.recall([(8, 0.9), (9, 0.85), (13, 0.8)])
        ids = [line.id for q in cards[0].quotes for line in q]
        self.assertEqual(len(ids), len(set(ids)))                                # 8 and 9 are adjacent
        self.assertEqual([[line.id for line in q] for q in cards[0].quotes], [[7, 8, 9, 10], [12, 13, 14]])
        # a container whose messages all left the views no longer counts as analysed
        await self.admin.execute("INSERT INTO analysis.containers (container_id, assigned_through) VALUES (999, 0)")
        analysed, total = await R.coverage(self.admin)
        self.assertLessEqual(analysed, total)
        self.assertEqual((analysed, total), (1, 1))

    async def test_deleted_messages_never_appear(self) -> None:
        await self.admin.execute("UPDATE messages SET deleted_at = now(), content = NULL, raw = NULL,"
                                 " content_state = 'deleted' WHERE id = 2")
        cards = await self.recall([(2, 0.9), (1, 0.7)])
        self.assertEqual(len(cards), 1)
        self.assertNotIn(2, [line.id for q in cards[0].quotes for line in q])
        self.assertEqual(cards[0].size, 2)


if __name__ == "__main__":
    unittest.main()
