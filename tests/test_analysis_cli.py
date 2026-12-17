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
                cli.derive_job("postgresql://unused", 1, lambda: freed.append(True))
                cli.derive_job("postgresql://unused", 1, None)      # a model loaded by someone else: never
            self.assertEqual(freed, [True])


if __name__ == "__main__":
    unittest.main()
