from pathlib import Path
from tempfile import TemporaryDirectory
import contextlib
import io
import os
import unittest
from unittest import mock

from panoptibot.bot.doctor import DoctorResult, check_writable_directory


class DoctorTest(unittest.TestCase):
    def test_check_writable_directory_creates_missing_path(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "copycat"

            result = check_writable_directory("copycat_dir", path)

            self.assertEqual(result, DoctorResult("copycat_dir", True, str(path)))
            self.assertTrue(path.exists())


class DoctorScopeTest(unittest.TestCase):
    def test_check_scope_reports_invalid_file(self) -> None:
        from panoptibot.bot.doctor import check_scope

        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "scope.toml"
            path.write_text("version = 1\nguild_id = 0\nannounce_channel_id = 0\n", encoding="utf-8")
            result = check_scope(path)
        self.assertFalse(result.ok)
        self.assertIn("guild_id", result.detail)


class DoctorScriptTest(unittest.TestCase):
    def test_missing_database_url_prints_failed_and_exits_1(self) -> None:
        from scripts import doctor

        out = io.StringIO()
        with (
            mock.patch("panoptibot.bot.config.load_dotenv"),
            mock.patch.dict(os.environ, {}, clear=True),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as raised,
        ):
            doctor.main()
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("FAILED", out.getvalue())
        self.assertIn("DATABASE_URL", out.getvalue())


if __name__ == "__main__":
    unittest.main()
