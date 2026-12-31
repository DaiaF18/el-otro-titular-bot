import json
import os
import unittest
from unittest import mock

import publish_make_webhook as pmw


class _FakeResp:
    def __init__(self, text="Accepted", status=200):
        self._text = text.encode("utf-8")
        self.status = status

    def read(self):
        return self._text

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class MakeWebhookTests(unittest.TestCase):
    def test_is_make_enabled(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(pmw.is_make_enabled())
        with mock.patch.dict(os.environ, {"MAKE_WEBHOOK_URL": "https://hook.us2.make.com/abc"}, clear=True):
            self.assertTrue(pmw.is_make_enabled())

    def test_send_to_make_requires_drive_file_id(self):
        with self.assertRaises(ValueError):
            pmw.send_to_make("https://hook.us2.make.com/abc", {"channel": "archivo-del-futbol", "media_type": "reel"})

    def test_send_to_make_posts_json_and_returns_response(self):
        captured = {}

        def fake_urlopen(req, timeout=45):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["secret"] = req.get_header("X-webhook-secret")
            return _FakeResp("Accepted", status=200)

        with mock.patch.object(pmw.urllib.request, "urlopen", side_effect=fake_urlopen):
            out = pmw.send_to_make(
                "https://hook.us2.make.com/test123",
                {
                    "channel": "archivo-del-futbol",
                    "media_type": "reel",
                    "drive_file_id": "1abcXYZ",
                    "title": "El Maracanazo",
                    "message": "Resumen",
                    "comment": "Fuentes",
                },
                webhook_secret="mysec",
            )
        self.assertTrue(out["ok"])
        self.assertEqual(out["response"], "Accepted")
        self.assertEqual(captured["url"], "https://hook.us2.make.com/test123")
        self.assertEqual(captured["body"]["drive_file_id"], "1abcXYZ")
        self.assertEqual(captured["secret"], "mysec")


if __name__ == "__main__":
    unittest.main()
