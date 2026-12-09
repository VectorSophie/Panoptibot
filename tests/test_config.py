import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from panoptibot.bot.config import ANALYSIS_WINDOW_DAYS, RECENT_WINDOW_DAYS, load_settings


class ConfigTest(unittest.TestCase):
    def test_loads_required_and_defaults(self) -> None:
        with TemporaryDirectory() as temp_dir:
            env = {
                "DISCORD_TOKEN": "t",
                "ADMIN_CHANNEL_ID": "42",
                "DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/panoptibot",
                "PANOPTIBOT_HOME": temp_dir,
            }
            with mock.patch.dict(os.environ, env, clear=True), mock.patch(
                "panoptibot.bot.config.load_dotenv"
            ):
                settings = load_settings()

            self.assertEqual(settings.admin_channel_id, 42)
            self.assertIsNone(settings.guild_id)
            self.assertEqual(settings.server_tz, "Asia/Seoul")
            self.assertEqual(settings.qdrant_url, "http://127.0.0.1:6333")
            self.assertTrue((Path(temp_dir) / "logs" / "errors").is_dir())
        self.assertEqual((ANALYSIS_WINDOW_DAYS, RECENT_WINDOW_DAYS), (30, 7))

    def test_missing_database_url_fails(self) -> None:
        with mock.patch.dict(os.environ, {"DISCORD_TOKEN": "t", "ADMIN_CHANNEL_ID": "1"}, clear=True), mock.patch(
            "panoptibot.bot.config.load_dotenv"
        ):
            with self.assertRaisesRegex(RuntimeError, "DATABASE_URL"):
                load_settings()


if __name__ == "__main__":
    unittest.main()
