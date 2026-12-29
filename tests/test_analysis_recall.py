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


class RerankClientTest(unittest.IsolatedAsyncioTestCase):
    """The bot's side of the experimental reranking: it reorders on a good reply and keeps its own order otherwise."""
    async def asyncSetUp(self) -> None:
        from aiohttp import web
        self.reply: tuple = (200, {"marks": [0, 3, 1]})
        self.delay = 0.0

        async def handler(request):
            self.body = await request.json()
            await asyncio.sleep(self.delay)
            status, body = self.reply
            return web.json_response(body, status=status)
        app = web.Application()
        app.router.add_post("/rerank", handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.groups = [{"conversation": c, "hits": [c * 10, c * 10 + 1, c * 10 + 2]} for c in (1, 2, 3, 4)]

    async def asyncTearDown(self) -> None:
        await self.runner.cleanup()

    async def test_reorders_the_head_and_keeps_the_tail(self) -> None:
        with mock.patch.object(R, "RERANK_CANDIDATES", 3):
            out, how = await R.rerank(self.url, "t", "q", self.groups, 5)
        self.assertEqual(([g["conversation"] for g in out], how), ([2, 3, 1, 4], "reranked"))
        self.assertEqual(self.body["candidates"][0], {"conversation": 1, "hits": [10, 11]})   # ids only

    async def test_falls_back_when_not_loaded_busy_slow_or_malformed(self) -> None:
        for reply, delay in (((503, {"error": "model not loaded"}), 0), ((200, {"marks": [1]}), 0),
                             ((200, {"marks": [0, 3, 1, 2]}), 1.0)):
            self.reply, self.delay = reply, delay
            out, how = await R.rerank(self.url, "t", "q", self.groups, 0.3)
            self.assertEqual([g["conversation"] for g in out], [1, 2, 3, 4])
            self.assertTrue(how.startswith("fallback"))
        out, how = await R.rerank("http://127.0.0.1:9", "t", "q", self.groups, 0.3)   # nothing listening
        self.assertTrue(how.startswith("fallback") and out == self.groups)


class RerankServiceTest(unittest.TestCase):
    def test_never_loads_a_model_and_sheds_load(self) -> None:
        import threading
        from panoptibot.analysis import rerank as RK
        env = {"swap_url": "http://127.0.0.1:9", "model": "m", "endpoint": "", "db_url": "", "budget": 1}
        self.assertEqual(RK.handle({"query": "q", "candidates": []}, env, threading.BoundedSemaphore(1))[0], 503)
        with mock.patch.object(RK, "model_ready", return_value=True):
            busy = threading.BoundedSemaphore(1)
            busy.acquire()
            self.assertEqual(RK.handle({"query": "q", "candidates": []}, env, busy), (503, {"error": "busy"}))
            self.assertEqual(RK.handle({"candidates": []}, env, threading.BoundedSemaphore(1))[0], 400)
