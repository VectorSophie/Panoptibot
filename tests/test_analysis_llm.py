"""The LLM client against a local stub server: thinking is dropped, 429 is waited out, invalid JSON is None."""
import asyncio
import json
import unittest
from unittest import mock

from aiohttp import web

from panoptibot.analysis import llm as L


class ClientTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.replies: list = []
        self.bodies: list = []

        async def handler(request: web.Request) -> web.Response:
            self.bodies.append(await request.json())
            status, content = self.replies.pop(0)
            if status != 200:
                return web.Response(status=status)
            return web.json_response({"choices": [{"message": {"content": content, "reasoning_content": "secret"}}],
                                      "usage": {"prompt_tokens": 3, "completion_tokens": 2}})

        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.endpoint = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1"

    async def asyncTearDown(self) -> None:
        await self.runner.cleanup()

    async def test_busy_is_waited_out_and_output_parsed(self) -> None:
        self.replies = [(429, None)] * 8 + [(200, json.dumps({"a": 1}))]   # longer than the connection backoff
        with mock.patch.object(L.asyncio, "sleep", new=mock.AsyncMock()):
            async with L.LLM(self.endpoint, "m") as llm:
                out = await llm.json("p", {"type": "object"}, think=True, max_tokens=10)
        self.assertEqual(out, {"a": 1})
        self.assertEqual((llm.usage.calls, llm.usage.retries, llm.usage.prompt_tokens), (1, 8, 3))
        self.assertEqual(self.bodies[0]["chat_template_kwargs"], {"enable_thinking": True})

    async def test_invalid_json_is_none_and_client_errors_raise(self) -> None:
        self.replies = [(200, "not json"), (400, None)]
        async with L.LLM(self.endpoint, "m") as llm:
            self.assertIsNone(await llm.json("p", {}, think=False, max_tokens=10))
            with self.assertRaises(L.aiohttp.ClientResponseError):
                await llm.json("p", {}, think=False, max_tokens=10)

    async def test_gives_up_on_busy_after_patience(self) -> None:
        self.replies = [(429, None)] * 200
        with mock.patch.object(L.asyncio, "sleep", new=mock.AsyncMock()):
            async with L.LLM(self.endpoint, "m") as llm:
                with self.assertRaises(L.aiohttp.ClientResponseError):
                    await llm.json("p", {}, think=False, max_tokens=10)
        self.assertEqual(llm.usage.retries, 63)  # 5+10+20+40, then 59 waits of 60 s pass the hour


if __name__ == "__main__":
    unittest.main()

    async def test_text_is_unconstrained_and_returned_as_is(self) -> None:
        self.replies = [(200, 'He said "hi" and left.')]
        async with L.LLM(self.endpoint, "m") as llm:
            self.assertEqual(await llm.text("p", think=False, max_tokens=10), 'He said "hi" and left.')
        self.assertNotIn("response_format", self.bodies[0])
