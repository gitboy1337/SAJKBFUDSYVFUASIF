import os
import tempfile
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from mirror_platform.config import load_config


class PlatformConfigTests(unittest.TestCase):
    def test_loads_and_normalizes_required_constructor_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            values = {
                "BUILDER_BOT_TOKEN": "123456:builder_token_example",
                "ADMIN_ID": "123456789",
                "ORIGINAL_BOT_USERNAME": "@OriginalOffersBot",
                "WEBHOOK_BASE_URL": "https://mirror.example.bothost.ru/",
                "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
                "DATA_DIR": directory,
                "PLATFORM_DB": os.path.join(directory, "platform.sqlite3"),
                "PORT": "8000",
            }
            with patch.dict(os.environ, values, clear=False):
                config = load_config()

            self.assertEqual(config.original_bot_username, "originaloffersbot")
            self.assertEqual(config.webhook_base, "https://mirror.example.bothost.ru")
            self.assertEqual(config.admin_id, 123456789)
            self.assertEqual(config.port, 8000)
            self.assertTrue(config.data_dir.exists())

    def test_uses_bothost_bot_token_as_builder_token_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            values = {
                "BUILDER_BOT_TOKEN": "",
                "BOT_TOKEN": "123456:bot_host_token_example",
                "ADMIN_ID": "123456789",
                "ORIGINAL_BOT_USERNAME": "originaloffersbot",
                "WEBHOOK_BASE_URL": "https://mirror.example.bothost.ru",
                "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
                "DATA_DIR": directory,
                "PLATFORM_DB": os.path.join(directory, "platform.sqlite3"),
            }
            with patch.dict(os.environ, values, clear=False):
                config = load_config()

            self.assertEqual(config.builder_token, "123456:bot_host_token_example")


if __name__ == "__main__":
    unittest.main()
