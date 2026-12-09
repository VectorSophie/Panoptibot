from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import AsyncIterator
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import CHANNEL, make_author, make_fetched, make_reaction, make_scope
from panoptibot.db.database import Database
from panoptibot.ingest.facts import ChannelFacts, FetchedMessage
from panoptibot.ingest import store
from panoptibot.ingest.reconciler import Reconciler

OUT = ChannelFacts(id=300, name="vent", kind="TextChannel", parent_id=None, category_id=900)


class FakeSource:
    def __init__(self, messages: dict[int, list[FetchedMessage]]) -> None:
        self.messages = messages
        self.fail_after: int | None = None
        self.fail_channel: int | None = None  # None: any channel can fail
        self.yielded = 0
        self.channel_list = [CHANNEL, OUT]

    async def channels(self) -> list[ChannelFacts]:
        return self.channel_list

    async def history(
        self, channel_id: int, *, before: int | None = None, after: int | None = None
    ) -> AsyncIterator[FetchedMessage]:
        ordered = sorted(self.messages.get(channel_id, []), key=lambda f: f.facts.id)
        if after is not None:
            seq = [m for m in ordered if m.facts.id > after]
        elif before is not None:
            seq = [m for m in reversed(ordered) if m.facts.id < before]
        else:
            seq = list(reversed(ordered))
        for fetched in seq:
            if self.fail_after is not None and self.yielded >= self.fail_after and self.fail_channel in (None, channel_id):
                raise RuntimeError("discord went away")
            self.yielded += 1
            yield fetched


async def rows(url: str, query: str) -> list[tuple]:
    async with await psycopg.AsyncConnection.connect(url) as conn:
        return await (await conn.execute(query)).fetchall()


@requires_db
class ReconcilerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._db = fresh_database()
        self.url = await self._db.__aenter__()
        self.gate = True
        self.beats: list[dict] = []
        self.source = FakeSource({100: [make_fetched(i) for i in range(1, 251)], 300: [make_fetched(999, channel_id=300)]})

    async def asyncTearDown(self) -> None:
        await self._db.__aexit__(None, None, None)

    def reconciler(self, scope=None) -> Reconciler:
        async def beat(details: dict) -> None:
            self.beats.append(details)

        return Reconciler(Database(self.url), self.source, scope or make_scope(), gate_open=lambda: self.gate,
                          beat=beat, clock=lambda: datetime(2026, 12, 9, tzinfo=UTC))

    async def test_backfill_ingests_in_scope_only(self) -> None:
        summary = await self.reconciler().run_once()
        self.assertEqual((summary.channels, summary.ingested), (1, 250))
        self.assertEqual(await rows(self.url, "SELECT count(*) FROM messages"), [(250,)])
        self.assertEqual(await rows(self.url, "SELECT backfill_complete FROM ingest_cursors"), [(True,)])
        self.assertTrue(self.beats)

    async def test_interrupted_backfill_records_failure_and_resumes(self) -> None:
        self.source.fail_after = 150
        summary = await self.reconciler().run_once()
        self.assertEqual(summary.failed, [100])
        self.assertEqual(self.beats[-1]["phase"], "done")
        self.assertEqual(self.beats[-1]["failed"], [100])
        self.assertEqual(await rows(self.url, "SELECT count(*) FROM messages"), [(100,)])
        self.assertEqual(await rows(self.url, "SELECT backfill_complete FROM ingest_cursors"), [(False,)])
        self.source.fail_after = None
        summary = await self.reconciler().run_once()
        self.assertEqual(summary.failed, [])
        self.assertEqual(await rows(self.url, "SELECT count(*), min(id), max(id) FROM messages"), [(250, 1, 250)])

    async def test_failing_channel_does_not_stop_the_next(self) -> None:
        second = ChannelFacts(id=101, name="two", kind="TextChannel", parent_id=None, category_id=1)
        self.source.channel_list = [CHANNEL, second]
        self.source.messages[101] = [make_fetched(5000, channel_id=101)]
        self.source.fail_after, self.source.fail_channel = 0, 100
        summary = await self.reconciler(make_scope(include=frozenset({100, 101}))).run_once()
        self.assertEqual(summary.failed, [100])
        self.assertEqual(await rows(self.url, "SELECT channel_id FROM messages"), [(101,)])
        self.assertEqual(self.beats[-1]["phase"], "done")
        self.assertEqual(self.beats[-1]["failed"], [100])

    async def test_resumed_backfill_does_not_mark_verified(self) -> None:
        self.source.fail_after = 150
        await self.reconciler().run_once()
        self.source.fail_after = None
        await self.reconciler().run_once()
        self.assertEqual(await rows(self.url, "SELECT backfill_complete, last_verified_at FROM ingest_cursors"), [(True, None)])
        await self.reconciler().run_once()  # verify runs next time
        self.assertEqual(await rows(self.url, "SELECT last_verified_at IS NOT NULL FROM ingest_cursors"), [(True,)])

    async def test_catch_up_ingests_new_messages(self) -> None:
        await self.reconciler().run_once()
        self.source.messages[100].append(make_fetched(251))
        summary = await self.reconciler().run_once()
        self.assertEqual(summary.ingested, 1)
        self.assertEqual(await rows(self.url, "SELECT max(id) FROM messages"), [(251,)])

    async def test_verify_marks_deleted_and_fills_content(self) -> None:
        self.gate = False
        await self.reconciler().run_once()
        self.assertEqual(await rows(self.url, "SELECT DISTINCT content_state FROM messages"), [("pending",)])
        self.gate = True
        self.source.messages[100] = [m for m in self.source.messages[100] if m.facts.id != 7]
        summary = await self.reconciler().run_once(force_verify=True)
        self.assertEqual(summary.deleted, 1)
        states = dict(await rows(self.url, "SELECT content_state, count(*) FROM messages GROUP BY 1"))
        self.assertEqual(states, {"stored": 249, "deleted": 1})

    async def test_reaction_mismatch_resyncs_users(self) -> None:
        a, b = make_author(10, "a"), make_author(11, "b")
        self.source.messages[100] = [make_fetched(1, reactions=(make_reaction("A", [a, b]),))]
        await self.reconciler().run_once()
        self.source.messages[100] = [make_fetched(1, reactions=(make_reaction("A", [a]),))]
        await self.reconciler().run_once(force_verify=True)
        self.assertEqual(
            await rows(self.url, "SELECT user_id FROM reactions WHERE removed_at IS NULL"), [(10,)]
        )

    async def test_failed_verify_scan_deletes_nothing(self) -> None:
        await self.reconciler().run_once()
        self.source.messages[100] = [m for m in self.source.messages[100] if m.facts.id > 100]
        self.source.fail_after = self.source.yielded + 10
        summary = await self.reconciler().run_once(force_verify=True)
        self.assertEqual(summary.failed, [100])
        self.assertEqual(await rows(self.url, "SELECT count(*) FROM messages WHERE deleted_at IS NOT NULL"), [(0,)])

    async def test_live_reaction_after_fetch_time_survives_resync(self) -> None:
        a = make_author(10, "a")
        self.source.messages[100] = [make_fetched(1, reactions=(make_reaction("A", [a]),))]
        await self.reconciler().run_once()
        now = datetime(2026, 12, 9, tzinfo=UTC)
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            await store.add_reaction(conn, 1, make_author(12, "c"), "A", reacted_at=now + timedelta(seconds=1), source="live")
            await store.add_reaction(conn, 1, make_author(13, "d"), "B", reacted_at=now + timedelta(seconds=1), source="live")
        # fetched message shows only a's "A" (count 1 != stored 2) and no "B" at all
        await self.reconciler().run_once(force_verify=True)
        self.assertEqual(
            await rows(self.url, "SELECT user_id, emoji FROM reactions WHERE removed_at IS NULL ORDER BY 1"),
            [(10, "A"), (12, "A"), (13, "B")],
        )


if __name__ == "__main__":
    unittest.main()
