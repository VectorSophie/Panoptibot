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

    async def test_rerank_passages_in_one_read_match_the_whole_conversation_read(self) -> None:
        from panoptibot.analysis import rerank as RK
        for mid in range(6, 30):
            await self.post(mid, f"a: more {mid}", ANN)
        await self.run_stream(TagModel())
        await self.admin.execute("UPDATE messages SET deleted_at = now(), content = NULL, raw = NULL,"
                                 " content_state = 'deleted' WHERE id = 11")
        conv = dict(await (await self.admin.execute(
            "SELECT message_id, conversation_id FROM analysis.assignments WHERE message_id IN (1, 4)")).fetchall())

        async def whole(cid, best):          # the per-conversation read this replaced
            rows = await (await self.admin.execute(
                "SELECT m.id, m.created_at, u.display_name, m.content FROM v_messages m JOIN v_members u"
                " ON u.id = m.author_id JOIN analysis.assignments a ON a.message_id = m.id AND a.conversation_id = %s"
                " ORDER BY m.id", (cid,))).fetchall()
            pos = {r[0]: k for k, r in enumerate(rows)}
            shown = sorted({j for mid in best[:2] if mid in pos for j in range(pos[mid] - RK.AROUND,
                            pos[mid] + RK.AROUND + 1) if 0 <= j < len(rows)})
            return (str(rows[0][1].date()) if rows else "?", "",
                    "\n".join(f"{rows[j][2]}: {(rows[j][3] or '[attachment]')[:RK.TEXT_MAX]}" for j in shown[:40]))
        cands = [(conv[1], [20, 9, 25]), (conv[4], [5]), (conv[1], [12, 4]), (987654, [1])]
        got = await RK.passages_many(self.admin, cands)
        self.assertEqual(got, [await whole(c, b) for c, b in cands])
        self.assertIn("a: more 20", got[0][2])
        self.assertNotIn("a: more 25", got[0][2])                      # only the two best hits
        self.assertNotIn("a: more 11", got[0][2])                      # deleted: not in the views
        self.assertEqual(got[3], ("?", "", ""))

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
        self.reply: tuple = (200, {"order": [1, 2, 0], "stages": "gte+model"})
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
        for reply, delay in (((503, {"error": "model not loaded"}), 0), ((200, {"order": [9]}), 0),
                             ((200, {"order": [0, 0]}), 0), ((200, {"order": [1, 0]}), 1.0)):
            self.reply, self.delay = reply, delay
            out, how = await R.rerank(self.url, "t", "q", self.groups, 0.3)
            self.assertEqual([g["conversation"] for g in out], [1, 2, 3, 4])
            self.assertTrue(how.startswith("fallback"))
        out, how = await R.rerank("http://127.0.0.1:9", "t", "q", self.groups, 0.3)   # nothing listening
        self.assertTrue(how.startswith("fallback") and out == self.groups)

    async def test_reads_a_window_that_includes_what_fusion_finds(self) -> None:
        groups = [{"conversation": c, "hits": [c], "rrf": 0.01} for c in range(1, 41)]
        groups[35]["rrf"] = 0.5                     # many hits: deep in the production order, first by fusion
        self.assertEqual([g["conversation"] for g in R.window(groups)][:3], [1, 36, 2])
        self.assertEqual(len(R.window([{"conversation": c, "hits": [c]} for c in range(150)])), R.RERANK_CANDIDATES)
        self.reply = (200, {"order": [1, 5], "stages": "gte"})   # the service read fewer than were sent
        out, how = await R.rerank(self.url, "t", "q", groups, 5)
        self.assertEqual(how, "reranked by the small model")
        self.assertEqual([g["conversation"] for g in out][:4], [36, 5, 1, 2])   # the rest keep the production order
        self.assertEqual(sorted(g["conversation"] for g in out), list(range(1, 41)))
        self.reply = (503, {"error": "model busy"})
        out, _ = await R.rerank(self.url, "t", "q", groups, 5)
        self.assertEqual(out, groups)                # a fallback is today's order exactly

    async def test_names_the_reason_for_a_fallback(self) -> None:
        cases = [((503, {"error": "model not loaded"}), 0, "fallback (model not loaded)"),
                 ((503, {"error": "model busy"}), 0, "fallback (model busy)"),
                 ((503, {"error": "busy"}), 0, "fallback (service busy)"),
                 ((504, {"error": "budget exceeded"}), 0, "fallback (budget exceeded)"),
                 ((500, {}), 0, "fallback (HTTP 500)"),
                 ((200, {"order": [7]}), 0, "fallback (bad reply)"),
                 ((200, {"order": []}), 0, "fallback (bad reply)"),
                 ((200, {"order": ["1"]}), 0, "fallback (bad reply)"),
                 ((200, {"nope": 1}), 0, "fallback (bad reply)"),
                 ((200, ["order"]), 0, "fallback (bad reply)"),
                 ((200, {"order": [1, 0]}), 1.0, "fallback (timed out)")]
        for reply, delay, want in cases:
            self.reply, self.delay = reply, delay
            out, how = await R.rerank(self.url, "t", "q", self.groups, 0.3)
            self.assertEqual((how, out), (want, self.groups))
        self.assertEqual((await R.rerank("http://127.0.0.1:9", "t", "q", self.groups, 0.3))[1],
                         "fallback (unreachable)")


class SearchRetryTest(unittest.TestCase):
    """Qdrant search retries what may pass (refused, timed out, 5xx) and not a malformed request (4xx)."""
    def run_with(self, effects):
        import urllib.error
        calls = []

        def fake(*args, **kwargs):
            calls.append(kwargs.get("timeout"))
            e = effects[len(calls) - 1]
            if isinstance(e, Exception):
                raise e
            return e
        stats = {}
        with mock.patch.object(R.V, "qdrant", side_effect=fake), mock.patch.object(R.time, "sleep"):
            try:
                return R.search("u", "k", [0.1], None, None, None, stats), stats, calls
            except R.Unavailable as exc:
                return exc, stats, calls

    def test_retries_transient_failures(self) -> None:
        import urllib.error
        ok = {"result": [{"id": 5, "score": 0.9}]}
        out, stats, calls = self.run_with([urllib.error.URLError("refused"), TimeoutError(), ok])
        self.assertEqual((out, stats["search_tries"], calls), ([(5, 0.9)], 3, [R.SEARCH_TIMEOUT] * 3))
        out, stats, _ = self.run_with([urllib.error.HTTPError("u", 503, "x", {}, None), ok])
        self.assertEqual((out, stats["search_tries"]), ([(5, 0.9)], 2))

    def test_gives_up_after_the_tries_or_on_a_client_error(self) -> None:
        import urllib.error
        out, stats, _ = self.run_with([urllib.error.URLError("refused")] * 3)
        self.assertIsInstance(out, R.Unavailable)
        self.assertEqual(stats["search_tries"], 3)
        out, stats, _ = self.run_with([urllib.error.HTTPError("u", 400, "bad", {}, None)])
        self.assertEqual((str(out), stats["search_tries"]), ("Qdrant answered 400", 1))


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

    def test_declines_at_once_when_other_work_uses_the_model(self) -> None:
        import threading
        from panoptibot.analysis import rerank as RK
        metrics = ('# HELP x\nvllm:num_requests_running{model_name="m"} 9.0\n'
                   'vllm:num_requests_waiting{model_name="m"} 0.0\n')
        with mock.patch.object(RK.urllib.request, "urlopen") as op:
            op.return_value.__enter__.return_value.read.return_value = metrics.encode()
            self.assertEqual(RK.model_load("http://x/metrics"), (9.0, 0.0))
        self.assertTrue(RK.others_busy((9.0, 0.0), 0))         # the nightly run's lanes
        self.assertFalse(RK.others_busy((1.0, 0.0), 0))        # someone chatting
        self.assertFalse(RK.others_busy((5.0, 0.0), 1))        # this service's own four plus one
        self.assertTrue(RK.others_busy((1.0, 2.0), 0))         # anything queued
        self.assertFalse(RK.others_busy(None, 0))              # unknown: the budget still applies
        self.assertIsNone(RK.model_load("http://127.0.0.1:9/metrics"))
        env = {"swap_url": "", "model": "m", "endpoint": "", "db_url": "", "budget": 1, "metrics_url": "http://m"}
        slots = threading.BoundedSemaphore(2)
        with mock.patch.object(RK, "model_ready", return_value=True), \
                mock.patch.object(RK, "model_load", return_value=(12.0, 3.0)):
            self.assertEqual(RK.handle({"query": "q", "candidates": []}, env, slots), (503, {"error": "model busy"}))
        self.assertTrue(slots.acquire(blocking=False) and slots.acquire(blocking=False))   # no slot was taken


class RerankStagesTest(unittest.TestCase):
    """gte orders everything it is given; the model marks gte's top CANDIDATES only when allowed and in time."""
    def run_rank(self, scores, marks=None, use_model=True, left=20.0, gte="dir", judge_delay=0.0, n=4):
        from panoptibot.analysis import rerank as RK
        n = len(scores) if scores else n
        cands = [{"conversation": c, "hits": [c]} for c in range(n)]

        class Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        async def connect(*a, **k):
            return Conn()

        async def passages_many(conn, cands):
            return [("2026-01-01", "", "" if cid == n - 1 else f"text {cid}") for cid, _ in cands]   # last: no text

        async def judge(endpoint, model, query, shown):
            await asyncio.sleep(judge_delay)
            return [marks[int(s[2].split()[1])] for s in shown]

        def gte_scores(path, query, docs):
            if scores is None:
                raise RuntimeError("no weights")
            return list(scores)
        env = {"db_url": "", "endpoint": "", "model": "m", "gte_dir": gte}
        with mock.patch.object(RK.psycopg.AsyncConnection, "connect", connect), \
                mock.patch.object(RK, "passages_many", passages_many), mock.patch.object(RK, "judge", judge), \
                mock.patch.object(RK, "gte_scores", gte_scores), mock.patch.object(RK, "CANDIDATES", 3):
            return asyncio.run(RK.rank(env, "q", cands, use_model, RK.time.monotonic() + left))

    def test_gte_then_model_on_its_top(self) -> None:
        scores = [0.1, 0.9, 0.5, 0.7, 0.3, 9.0]          # the last has no text: always last
        self.assertEqual(self.run_rank(scores, use_model=False), ([1, 3, 2, 4, 0, 5], "gte"))
        marks = {1: 1, 3: 3, 2: 1}                       # the model sees gte's top 3 only; ties keep gte's order
        self.assertEqual(self.run_rank(scores, marks), ([3, 1, 2, 4, 0, 5], "gte+model"))

    def test_model_skipped_when_short_of_time_and_gte_failure_leaves_the_model(self) -> None:
        scores = [0.1, 0.9, 0.5, 0.7]
        self.assertEqual(self.run_rank(scores, {}, left=2.0), ([1, 2, 0, 3], "gte"))
        self.assertEqual(self.run_rank(None, {0: 0, 1: 2, 2: 3}), ([2, 1, 0, 3], "model"))
        with self.assertRaises(LookupError):
            self.run_rank(None, use_model=False)

    def test_model_running_out_of_time_keeps_gte_order(self) -> None:
        from panoptibot.analysis import rerank as RK
        with mock.patch.object(RK, "MODEL_MIN_SECONDS", 0.1):
            got = self.run_rank([0.1, 0.9, 0.5, 0.7], {0: 3, 1: 3, 2: 3, 3: 3}, left=1.3, judge_delay=1.0)
        self.assertEqual(got, ([1, 2, 0, 3], "gte"))

    def test_with_gte_the_service_answers_when_the_model_is_out(self) -> None:
        import threading
        from panoptibot.analysis import rerank as RK
        env = {"swap_url": "http://127.0.0.1:9", "model": "m", "endpoint": "", "db_url": "", "budget": 5,
               "gte_dir": "dir"}

        async def rank(env, query, cands, use_model, deadline):
            return list(range(len(cands)))[::-1], "gte+model" if use_model else "gte"
        with mock.patch.object(RK, "rank", rank):
            cands = [{"conversation": c, "hits": [c]} for c in range(150)]
            code, body = RK.handle({"query": "q", "candidates": cands}, env, threading.BoundedSemaphore(1))
            self.assertEqual((code, body["stages"], len(body["order"])), (200, "gte", RK.GTE_POOL))
            with mock.patch.object(RK, "model_ready", return_value=True), \
                    mock.patch.object(RK, "model_load", return_value=(12.0, 3.0)):
                env["metrics_url"] = "http://m"
                self.assertEqual(RK.handle({"query": "q", "candidates": cands[:2]}, env,
                                           threading.BoundedSemaphore(1))[1]["stages"], "gte")   # busy: gte only


class MetricLogTest(unittest.TestCase):
    def test_metrics_go_to_their_own_file(self) -> None:
        import json
        import tempfile
        from pathlib import Path
        from panoptibot.bot.logger import JsonlLogger
        with tempfile.TemporaryDirectory() as d:
            log = JsonlLogger("t", Path(d))
            log.metric("recall", {"result": "ok", "seconds": 1.2})
            (f,) = (Path(d) / "metrics").glob("*.jsonl")
            self.assertEqual(json.loads(f.read_text())["seconds"], 1.2)
            self.assertEqual(log.errors_last_hour(), 0)         # a metric is not an error
