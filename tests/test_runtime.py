from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import mock
import unittest

from factories import make_scope
from panoptibot.bot import runtime as runtime_module
from panoptibot.bot.context import ServiceContainer
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.runtime import Runtime
from panoptibot.ingest.reconciler import RunSummary


@asynccontextmanager
async def _conn():
    yield None


class FakeReconciler:
    def __init__(self, summary: RunSummary) -> None:
        self.summary, self.calls = summary, []

    async def run_once(self, *, force_verify: bool = False) -> RunSummary:
        self.calls.append(force_verify)
        return self.summary


class ReconcileTickTest(unittest.IsolatedAsyncioTestCase):
    def make(self, logs: str, summary: RunSummary | None = None) -> tuple[Runtime, FakeReconciler]:
        services = ServiceContainer(
            settings=None, logger=JsonlLogger("test", Path(logs)), rate_limiter=None,
            db=NS(connection=_conn), scope=make_scope(),
        )
        rt = Runtime(NS(), services)
        rt.reconciler = FakeReconciler(summary or RunSummary())
        return rt, rt.reconciler

    async def test_notice_failure_does_not_stop_reconcile(self) -> None:
        async def boom(*a, **k):
            raise RuntimeError("no permission")

        with TemporaryDirectory() as logs, mock.patch.object(runtime_module, "advance_gate", boom):
            rt, rec = self.make(logs)
            await rt._reconcile_once()
            self.assertEqual(rec.calls, [False])
            self.assertEqual(rt.services.logger.errors_last_hour(), 1)

    async def test_failed_channels_counted(self) -> None:
        async def closed(*a, **k):
            return False

        with TemporaryDirectory() as logs, mock.patch.object(runtime_module, "advance_gate", closed):
            rt, _ = self.make(logs, RunSummary(failed=[5, 6]))
            await rt._reconcile_once()
            self.assertEqual(rt.services.logger.errors_last_hour(), 1)
            self.assertIn("reconcile_channels_failed", next(Path(logs).rglob("*.jsonl")).read_text())

    async def test_notice_tick_wakes_next_tick(self) -> None:
        async def posts(conn, scope, *, now, post_notice):
            await post_notice("policy")
            return False

        with TemporaryDirectory() as logs, mock.patch.object(runtime_module, "advance_gate", posts):
            rt, _ = self.make(logs)
            sent = []

            async def send(text):
                sent.append(text)

            rt.client = NS(get_channel=lambda _id: NS(send=send))
            await rt._reconcile_once()
            self.assertEqual(sent, ["policy"])
            self.assertTrue(rt.services.wake.is_set())


if __name__ == "__main__":
    unittest.main()
