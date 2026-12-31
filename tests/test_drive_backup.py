import datetime
import io
import json
import os
import tempfile
import unittest
from unittest import mock
import urllib.error

import drive_backup


class _FakeResponse:
    def __init__(self, body=b"", status=200, headers=None):
        self._body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class DriveBackupTests(unittest.TestCase):
    def test_is_configured_checks_all_three_vars(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(drive_backup.is_configured())
        with mock.patch.dict(
            os.environ,
            {
                "GDRIVE_CLIENT_ID": "cid",
                "GDRIVE_CLIENT_SECRET": "csec",
                "GDRIVE_REFRESH_TOKEN": "rtok",
            },
            clear=True,
        ):
            self.assertTrue(drive_backup.is_configured())

    def test_build_dated_filename_sanitizes_slug(self):
        dt = datetime.datetime(2026, 12, 31, 4, 15, tzinfo=datetime.timezone.utc)
        name = drive_backup.build_dated_filename("Londres 1923: El Caballo!", ".mp4", now_utc=dt)
        self.assertEqual(name, "2026-12-31_0415_londres-1923-el-caballo.mp4")

    def test_backup_asset_safe_skips_when_unconfigured(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            res = drive_backup.backup_asset_safe("/tmp/nope.mp4", folder_id="folder123")
            self.assertIsNone(res)

    def test_resumable_upload_single_chunk_and_multi_chunk(self):
        with tempfile.TemporaryDirectory() as td:
            fpath = os.path.join(td, "sample.mp4")
            payload = b"A" * 10 + b"B" * 5
            with open(fpath, "wb") as f:
                f.write(payload)

            calls = []

            def fake_urlopen(req, timeout=30):
                calls.append((req.get_method(), req.full_url, dict(req.header_items())))
                if req.full_url == drive_backup.OAUTH_TOKEN_URL:
                    return _FakeResponse(json.dumps({"access_token": "tok_123"}))
                if req.full_url == drive_backup.DRIVE_RESUMABLE_UPLOAD_URL:
                    return _FakeResponse(b"", status=200, headers={"Location": "https://upload.example/session1"})
                if req.full_url == "https://upload.example/session1":
                    cr = req.get_header("Content-range")
                    if cr == "bytes 0-9/15":
                        raise urllib.error.HTTPError(
                            req.full_url, 308, "Resume Incomplete", {}, io.BytesIO(b"")
                        )
                    self.assertEqual(cr, "bytes 10-14/15")
                    return _FakeResponse(
                        json.dumps({"id": "file_99", "name": "reel.mp4", "webViewLink": "https://drive.google.com/file/d/file_99/view"}),
                        status=200,
                    )
                raise AssertionError(f"Unexpected URL: {req.full_url}")

            with mock.patch.object(drive_backup, "CHUNK_SIZE", 10), \
                 mock.patch.object(drive_backup.urllib.request, "urlopen", side_effect=fake_urlopen), \
                 mock.patch.dict(
                     os.environ,
                     {
                         "GDRIVE_CLIENT_ID": "cid",
                         "GDRIVE_CLIENT_SECRET": "csec",
                         "GDRIVE_REFRESH_TOKEN": "rtok",
                     },
                     clear=True,
                 ):
                out = drive_backup.upload_file(fpath, folder_id="fld_abc", filename="reel.mp4")

            self.assertEqual(out["id"], "file_99")
            self.assertEqual(len(calls), 4)


if __name__ == "__main__":
    unittest.main()
