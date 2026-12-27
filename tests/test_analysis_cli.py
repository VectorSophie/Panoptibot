"""scripts/analysis.py: a derive job stuck in gpuq makes the run free the GPU its own LLM holds (a fake gpuq)."""
import os
import stat
import tempfile
import unittest
from unittest import mock

from scripts import analysis as cli

FAKE_GPUQ = """#!/bin/sh
case "$1" in
  -s) echo queued ;;
  -w) exit 0 ;;
  -r) echo removed >> "$(dirname "$0")/log" ;;
  *) echo 7 ;;
esac
"""


class DeriveJobTest(unittest.TestCase):
    def test_frees_the_gpu_once_when_derive_waits(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            gpuq = os.path.join(d, "gpuq")
            with open(gpuq, "w") as f:
                f.write(FAKE_GPUQ)
            os.chmod(gpuq, stat.S_IRWXU)
            freed = []
            with mock.patch.dict(os.environ, {"GPU_RUN": f"{gpuq} -G 1"}), \
                    mock.patch.object(cli, "DERIVE_PATIENCE", 0), mock.patch.object(cli.time, "sleep"):
                cli.derive_job("postgresql://unused", 1, lambda: freed.append(True), deadline=0.0)
                cli.derive_job("postgresql://unused", 1, None, deadline=0.0)   # a model someone else loaded: never
            self.assertEqual(freed, [True])

    def test_withdraws_a_derive_job_that_cannot_start_before_the_deadline(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            gpuq = os.path.join(d, "gpuq")
            with open(gpuq, "w") as f:
                f.write(FAKE_GPUQ)
            os.chmod(gpuq, stat.S_IRWXU)
            with mock.patch.dict(os.environ, {"GPU_RUN": f"{gpuq} -G 1"}), mock.patch.object(cli.time, "sleep"):
                self.assertFalse(cli.derive_job("postgresql://unused", 1, None, deadline=0.0))
            with open(os.path.join(d, "log")) as f:
                self.assertEqual(f.read(), "removed\n")


class ConnectTest(unittest.IsolatedAsyncioTestCase):
    async def test_retries_a_dropped_connect(self) -> None:
        attempts = []

        async def flaky(*_a, **_k):
            attempts.append(1)
            if len(attempts) < 3:
                raise cli.psycopg.OperationalError("connection timeout expired")
            return "conn"

        with mock.patch.object(cli.psycopg.AsyncConnection, "connect", flaky), \
                mock.patch.object(cli.asyncio, "sleep", mock.AsyncMock()):
            self.assertEqual(await cli.connect("postgresql://unused"), "conn")
        self.assertEqual(len(attempts), 3)


if __name__ == "__main__":
    unittest.main()
