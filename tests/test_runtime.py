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
from panoptibot.scope.gate import GateAction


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
            return GateAction.WAIT_APPROVAL

        with TemporaryDirectory() as logs, mock.patch.object(runtime_module, "advance_gate", closed):
            rt, _ = self.make(logs, RunSummary(failed=[5, 6]))
            await rt._reconcile_once()
            self.assertEqual(rt.services.logger.errors_last_hour(), 1)
            self.assertIn("reconcile_channels_failed", next(Path(logs).rglob("*.jsonl")).read_text())

    async def test_long_notice_is_posted_in_order_in_chunks(self) -> None:
        async def posts(conn, scope, *, now, post_notice):
            await post_notice("\n".join(f"line {i:04d} " + "x" * 90 for i in range(60)))
            return GateAction.POST_NOTICE

        with TemporaryDirectory() as logs, mock.patch.object(runtime_module, "advance_gate", posts):
            rt, _ = self.make(logs)
            sent = []

            async def send(text):
                sent.append(text)

            rt.client = NS(get_channel=lambda _id: NS(send=send))
            await rt._reconcile_once()
            self.assertGreater(len(sent), 1)
            self.assertTrue(all(len(c) <= 2000 for c in sent))
            self.assertEqual("\n".join(sent).count("line "), 60)
            self.assertLess(sent[0].index("line 0000"), sent[-1].index("line 0059"))

    async def _tick_with(self, action: GateAction, *, was_open: bool) -> tuple[Runtime, FakeReconciler]:
        async def gate(*a, **k):
            return action

        with TemporaryDirectory() as logs, mock.patch.object(runtime_module, "advance_gate", gate):
            rt, rec = self.make(logs)
            rt.services.gate_open = was_open
            await rt._reconcile_once()
            return rt, rec

    async def test_enabling_the_gate_forces_one_verify(self) -> None:
        rt, rec = await self._tick_with(GateAction.ENABLE, was_open=False)
        self.assertTrue(rt.services.gate_open)
        self.assertEqual(rec.calls, [True])

    async def test_restart_with_open_gate_does_not_force_verify(self) -> None:
        rt, rec = await self._tick_with(GateAction.OPEN, was_open=False)
        self.assertTrue(rt.services.gate_open)
        self.assertEqual(rec.calls, [False])

    async def test_revoked_approval_closes_the_gate(self) -> None:
        rt, rec = await self._tick_with(GateAction.WAIT_APPROVAL, was_open=True)
        self.assertFalse(rt.services.gate_open)
        self.assertEqual(rec.calls, [False])


if __name__ == "__main__":
    unittest.main()
