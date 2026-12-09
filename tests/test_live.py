from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import make_scope
from panoptibot.bot.config import Settings
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.db.database import Database
from panoptibot.ingest import live
from panoptibot.ingest.discord_adapter import channel_facts, message_facts

NOW = datetime(2026, 12, 9, tzinfo=UTC)


def services(db_url: str, logs: Path) -> ServiceContainer:
    settings = Settings(
        discord_token="", admin_channel_id=1, database_url=db_url, qdrant_url="",
        qdrant_api_key="", scope_path=Path("scope.toml"), server_tz="Asia/Seoul", logs_dir=logs,
        log_retention_days=30, command_rate_limit_count=4, command_rate_limit_window=60,
    )
    return ServiceContainer(
        settings=settings, logger=JsonlLogger("test", logs), rate_limiter=SlidingWindowRateLimiter(4, 60),
        db=Database(db_url, connect_timeout=1), scope=make_scope(), gate_open=True,
    )


def message(id: int, channel_id: int = 100, category_id: int = 1) -> NS:
    channel = NS(id=channel_id, name="general", category_id=category_id)
    author = NS(id=10, display_name="alice", name="alice", bot=False)
    return NS(
        id=id, guild=NS(id=1), channel=channel, author=author, created_at=NOW, edited_at=None,
        reference=None, mentions=[], attachments=[], stickers=[], content="hi",
        type=NS(value=0), flags=NS(value=0), embeds=[], reactions=[],
    )


class AdapterTest(unittest.TestCase):
    def test_thread_inherits_parent_category(self) -> None:
        parent = NS(id=100, name="general", category_id=7)
        thread = NS(id=555, name="t", parent_id=100, parent=parent)
        facts = channel_facts(thread)
        self.assertEqual((facts.parent_id, facts.category_id), (100, 7))

    def test_message_facts(self) -> None:
        facts = message_facts(message(1))
        self.assertEqual((facts.id, facts.channel_id, facts.author.id, facts.content), (1, 100, 10, "hi"))
        self.assertEqual(facts.raw, {"type": 0, "flags": 0, "embeds": []})


class LiveDownTest(unittest.IsolatedAsyncioTestCase):
    async def test_database_down_logs_and_does_not_raise(self) -> None:
        with TemporaryDirectory() as logs:
            svc = services("postgresql://nobody:x@127.0.0.1:1/none", Path(logs))
            await live.on_message(svc, message(1))
            self.assertTrue(list((Path(logs) / "errors").glob("*.jsonl")))


@requires_db
class LiveTest(unittest.IsolatedAsyncioTestCase):
    async def test_in_scope_stored_out_of_scope_ignored(self) -> None:
        with TemporaryDirectory() as logs:
            async with fresh_database() as url:
                svc = services(url, Path(logs))
                await live.on_message(svc, message(1))
                await live.on_message(svc, message(2, channel_id=300))
                await live.on_message(svc, message(3, category_id=900))
                await live.on_message_delete(svc, NS(guild_id=1, message_id=1))
                async with await psycopg.AsyncConnection.connect(url) as conn:
                    rows = await (await conn.execute("SELECT id, content_state FROM messages")).fetchall()
                    channels = await (await conn.execute("SELECT id FROM channels")).fetchall()
        self.assertEqual(rows, [(1, "deleted")])
        self.assertEqual(channels, [(100,)])

    async def _q(self, url: str, sql: str) -> list:
        async with await psycopg.AsyncConnection.connect(url) as conn:
            return await (await conn.execute(sql)).fetchall()

    async def test_delete_respects_channel_scope(self) -> None:
        in_scope, out_scope = message(1).channel, message(2, channel_id=300).channel
        with TemporaryDirectory() as logs:
            async with fresh_database() as url:
                svc = services(url, Path(logs))
                await live.on_message_delete(svc, NS(guild_id=1, message_id=2), out_scope)
                await live.on_message_delete(svc, NS(guild_id=1, message_id=3), in_scope)
                await live.on_message_delete(svc, NS(guild_id=1, message_id=4), None)
                await live.on_bulk_delete(svc, NS(guild_id=1, message_ids=[5, 6]), out_scope)
                await live.on_bulk_delete(svc, NS(guild_id=1, message_ids=[7, 8]), in_scope)
                await live.on_bulk_delete(svc, NS(guild_id=1, message_ids=[9]), None)
                await live.on_message_delete(svc, NS(guild_id=2, message_id=10), None)
                rows = await self._q(url, "SELECT id, content_state FROM messages ORDER BY id")
        self.assertEqual(rows, [(i, "deleted") for i in (3, 4, 7, 8, 9)])

    async def test_channel_and_thread_delete_mark_messages_deleted(self) -> None:
        with TemporaryDirectory() as logs:
            async with fresh_database() as url:
                svc = services(url, Path(logs))
                await live.on_message(svc, message(1))
                await live.on_message(svc, message(2, channel_id=300))
                await live.on_channel_delete(svc, 2, 100)  # another guild: ignored
                rows = await self._q(url, "SELECT id, content_state FROM messages ORDER BY id")
                self.assertEqual(rows, [(1, "stored")])
                await live.on_channel_delete(svc, 1, 100)
                rows = await self._q(url, "SELECT id, content_state FROM messages ORDER BY id")
        self.assertEqual(rows, [(1, "deleted")])

    async def test_reaction_add_and_remove(self) -> None:
        channel = message(1).channel
        member = NS(id=11, display_name="bob", name="bob", bot=False)
        with TemporaryDirectory() as logs:
            async with fresh_database() as url:
                svc = services(url, Path(logs))
                add = NS(guild_id=1, message_id=1, member=member, emoji="x", user_id=11)
                await live.on_reaction_add(svc, add, channel)
                added = await self._q(url, "SELECT reacted_at IS NOT NULL, removed_at IS NOT NULL FROM reactions")
                await live.on_reaction_remove(svc, add, channel)
                removed = await self._q(url, "SELECT reacted_at IS NOT NULL, removed_at IS NOT NULL FROM reactions")
        self.assertEqual(added, [(True, False)])
        self.assertEqual(removed, [(True, True)])

    async def test_bot_message_has_no_content_and_other_guild_ignored(self) -> None:
        bot_msg, foreign = message(1), message(2)
        bot_msg.author = NS(id=99, display_name="bot", name="bot", bot=True)
        foreign.guild = NS(id=2)
        with TemporaryDirectory() as logs:
            async with fresh_database() as url:
                svc = services(url, Path(logs))
                await live.on_message(svc, bot_msg)
                await live.on_message(svc, foreign)
                rows = await self._q(url, "SELECT id, content IS NULL FROM messages")
        self.assertEqual(rows, [(1, True)])

    async def test_scope_check_error_is_logged(self) -> None:
        broken = message(1)
        broken.channel = NS(id=100)  # no name: channel_facts raises
        with TemporaryDirectory() as logs:
            svc = services("postgresql://nobody:x@127.0.0.1:1/none", Path(logs))
            await live.on_message(svc, broken)
            self.assertTrue(list((Path(logs) / "errors").glob("*.jsonl")))


if __name__ == "__main__":
    unittest.main()
