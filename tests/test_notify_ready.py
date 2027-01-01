import os
import unittest
from unittest import mock

import notify_ready


class NotifyReadyTests(unittest.TestCase):
    def test_is_telegram_configured(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(notify_ready.is_telegram_configured())
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "999"}, clear=True):
            self.assertTrue(notify_ready.is_telegram_configured())

    def test_format_ready_message_includes_drive_link_and_copy(self):
        msg = notify_ready.format_ready_message(
            "El Otro Titular",
            "reel",
            "Titular de prueba",
            "https://drive.google.com/file/d/abc/view",
            "Texto listo #Noticias",
            "Fuente: Reuters",
        )
        self.assertIn("REEL NUEVO", msg)
        self.assertIn("El Otro Titular", msg)
        self.assertIn("https://drive.google.com/file/d/abc/view", msg)
        self.assertIn("Texto listo #Noticias", msg)
        self.assertIn("Fuente: Reuters", msg)

    def test_notify_skips_cleanly_when_unconfigured(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            res = notify_ready.notify_if_configured("El Otro Titular", "photo", "T", "https://x", "C")
            self.assertIsNone(res)


if __name__ == "__main__":
    unittest.main()
