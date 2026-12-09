from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
import io
import unittest
from contextlib import redirect_stderr

from panoptibot.bot.logger import JsonlLogger


class LoggerTest(unittest.TestCase):
    def test_unwritable_log_dir_does_not_raise(self) -> None:
        with TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "file"
            blocker.write_text("x")  # base_dir is a file, so mkdir fails
            logger = JsonlLogger("test", blocker)
            err = io.StringIO()
            with redirect_stderr(err):
                logger.error("boom", {"error": "x"})
            self.assertIn("boom", err.getvalue())
            self.assertEqual(logger.errors_last_hour(), 1)

    def test_disk_full_does_not_raise(self) -> None:
        with TemporaryDirectory() as tmp:
            logger = JsonlLogger("test", Path(tmp))
            with mock.patch.object(Path, "open", side_effect=OSError(28, "No space left")), redirect_stderr(io.StringIO()):
                logger.error("boom", {})


if __name__ == "__main__":
    unittest.main()
