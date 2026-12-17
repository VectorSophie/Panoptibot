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
        self.assertEqual([[line.id for line in q] for q in a.quotes], [[1, 2], [1, 2, 3]])   # chronological
        self.assertEqual([[line.hit for line in q] for q in a.quotes], [[True, False], [False, True, False]])
        self.assertEqual([how for how, *_ in a.related], ["replies"])            # 5 replies to 2 across conversations
        self.assertIsNone(a.title)                                               # untitled while text is stale
        embed = recall_cmd.render(a, 1)
        self.assertEqual(embed.title, "untitled")
        self.assertIn("https://discord.com/channels/1/", embed.description)
        self.assertIn("> **ann**: a: one", embed.description)

    async def test_deleted_messages_never_appear(self) -> None:
        await self.admin.execute("UPDATE messages SET deleted_at = now(), content = NULL, raw = NULL,"
                                 " content_state = 'deleted' WHERE id = 2")
        cards = await self.recall([(2, 0.9), (1, 0.7)])
        self.assertEqual(len(cards), 1)
        self.assertNotIn(2, [line.id for q in cards[0].quotes for line in q])
        self.assertEqual(cards[0].size, 2)


if __name__ == "__main__":
    unittest.main()
