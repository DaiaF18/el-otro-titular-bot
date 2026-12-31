"""Pruebas unitarias offline (con mocks) para publish_facebook_video.py.

No hace llamadas reales a red, no usa credenciales reales ni publica nada en Facebook.
"""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import publish_facebook_video as pfv


class FakeHTTPResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestPublishFacebookVideo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.video_path = os.path.join(self.tmp.name, "sample_reel.mp4")
        with open(self.video_path, "wb") as f:
            f.write(b"\x00" * 2048)

    def tearDown(self):
        self.tmp.cleanup()

    def test_validate_reel_draft_ok(self):
        res = pfv.validate_video_inputs(
            mode="reel",
            video_path=self.video_path,
            video_url=None,
            state="draft",
            scheduled_publish_time=None,
        )
        self.assertEqual(res["file_size"], 2048)

    def test_validate_reel_metadata_warnings(self):
        fake_meta = {
            "width": 480,
            "height": 854,
            "codec": "h264",
            "frame_rate": "15/1",
            "fps": 15.0,
            "duration_sec": 120.5,
        }
        with mock.patch("publish_facebook_video.probe_video_metadata", return_value=fake_meta):
            res = pfv.validate_video_inputs("reel", self.video_path, None, "draft", None)
        joined = " | ".join(res["warnings"])
        self.assertIn("540x960", joined)
        self.assertIn("FPS 15.0", joined)
        self.assertIn("120.5s", joined)

    def test_validate_scheduled_requires_valid_window_and_warns_for_reel(self):
        now = 1_800_000_000
        with self.assertRaises(SystemExit):
            pfv.validate_video_inputs("reel", self.video_path, None, "scheduled", None, now_ts=now)
        with self.assertRaises(SystemExit):
            pfv.validate_video_inputs("reel", self.video_path, None, "scheduled", now + 60, now_ts=now)
        ok = pfv.validate_video_inputs("reel", self.video_path, None, "scheduled", now + 40 * 86400, now_ts=now)
        joined = " | ".join(ok["warnings"])
        self.assertIn("29 días", joined)
        self.assertIn("scheduled", joined)

    def test_validate_video_url_rules(self):
        with self.assertRaises(SystemExit):
            pfv.validate_video_inputs("video", None, "https://example.com/a.mp4", "draft", None)
        with self.assertRaises(SystemExit):
            pfv.validate_video_inputs("reel", None, "ftp://example.com/a.mp4", "draft", None)
        with self.assertRaises(SystemExit):
            pfv.validate_video_inputs("reel", None, "https://video.xx.fbcdn.net/v/test.mp4", "draft", None)
        ok = pfv.validate_video_inputs("reel", None, "https://cdn.example.org/clip.mp4", "draft", None)
        self.assertIsNone(ok["file_size"])

    def test_publish_reel_3_step_flow_mocked(self):
        captured = []

        def fake_urlopen(req, timeout=30):
            captured.append((req.full_url, dict(req.header_items()), req.data))
            idx = len(captured)
            if idx == 1:
                return FakeHTTPResponse({
                    "video_id": "999888777",
                    "upload_url": "https://rupload.facebook.com/video-upload/v27.0/999888777",
                })
            if idx == 2:
                return FakeHTTPResponse({"success": True})
            return FakeHTTPResponse({"success": True, "post_id": "123_999888777"})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = pfv.publish_reel(
                page_id="12345",
                token="FAKE_TOKEN",
                video_path=self.video_path,
                title="Prueba Reel",
                description="Caption de prueba",
                state="draft",
                is_ai_generated=True,
            )

        self.assertEqual(res["mode"], "reel")
        self.assertEqual(res["state"], "draft")
        self.assertEqual(res["video_id"], "999888777")
        self.assertEqual(res["post_id"], "123_999888777")
        self.assertEqual(len(captured), 3)
        self.assertIn("/12345/video_reels", captured[0][0])
        self.assertIn("rupload.facebook.com/video-upload/v27.0/999888777", captured[1][0])
        self.assertEqual(captured[1][1].get("File_size"), "2048")
        self.assertEqual(captured[1][1].get("Offset"), "0")
        self.assertIn(b"video_state=DRAFT", captured[2][2])
        self.assertIn(b"is_ai_generated=true", captured[2][2])

    def test_publish_reel_fails_if_finish_returns_success_false(self):
        responses = iter([
            FakeHTTPResponse({"video_id": "111", "upload_url": "https://rupload.facebook.com/video-upload/v27.0/111"}),
            FakeHTTPResponse({"success": True}),
            FakeHTTPResponse({"success": False, "message": "Rejected"}),
        ])
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=30: next(responses)):
            with self.assertRaises(SystemExit) as ctx:
                pfv.publish_reel("12345", "FAKE", video_path=self.video_path, state="draft")
        self.assertIn("finish", str(ctx.exception))

    def test_publish_reel_hosted_url_flow_mocked(self):
        captured = []

        def fake_urlopen(req, timeout=30):
            captured.append((req.full_url, dict(req.header_items()), req.data))
            idx = len(captured)
            if idx == 1:
                return FakeHTTPResponse({
                    "video_id": "222",
                    "upload_url": "https://rupload.facebook.com/video-upload/v27.0/222",
                })
            if idx == 2:
                return FakeHTTPResponse({"success": True})
            return FakeHTTPResponse({"success": True})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = pfv.publish_reel(
                page_id="12345",
                token="FAKE_TOKEN",
                video_url="https://cdn.example.org/reel.mp4",
                state="published",
            )
        self.assertEqual(captured[1][1].get("File_url"), "https://cdn.example.org/reel.mp4")
        self.assertIsNone(res["post_id"])

    def test_publish_feed_video_chunked_flow_and_scheduled_mocked(self):
        captured = []

        def fake_urlopen(req, timeout=30):
            captured.append((req.full_url, req.data))
            idx = len(captured)
            if idx == 1:
                return FakeHTTPResponse({
                    "upload_session_id": "sess_1",
                    "video_id": "555444",
                    "start_offset": "0",
                    "end_offset": "1024",
                })
            if idx == 2:
                return FakeHTTPResponse({"start_offset": "1024", "end_offset": "2048"})
            if idx == 3:
                return FakeHTTPResponse({"start_offset": "2048", "end_offset": "2048"})
            return FakeHTTPResponse({"success": True})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = pfv.publish_feed_video(
                page_id="12345",
                token="FAKE_TOKEN",
                video_path=self.video_path,
                title="Video Feed",
                description="Descripción de prueba",
                state="scheduled",
                scheduled_publish_time=1_800_005_000,
            )

        self.assertEqual(res["mode"], "video")
        self.assertEqual(res["video_id"], "555444")
        self.assertEqual(res["chunks_uploaded"], 2)
        self.assertIn("graph-video.facebook.com", captured[0][0])
        self.assertIn(b"unpublished_content_type=SCHEDULED", captured[3][1])
        self.assertIn(b"scheduled_publish_time=1800005000", captured[3][1])

    def test_publish_feed_video_aborts_on_stalled_offsets(self):
        responses = iter([
            FakeHTTPResponse({"upload_session_id": "s1", "video_id": "v1", "start_offset": "0", "end_offset": "1024"}),
            FakeHTTPResponse({"start_offset": "0", "end_offset": "1024"}),
        ])
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=30: next(responses)):
            with self.assertRaises(SystemExit) as ctx:
                pfv.publish_feed_video("12345", "FAKE", self.video_path, state="draft")
        self.assertIn("no avanzan", str(ctx.exception))

    def test_publish_feed_video_retries_transient_chunk_error(self):
        calls = {"n": 0}

        def fake_urlopen(req, timeout=30):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeHTTPResponse({"upload_session_id": "s1", "video_id": "v1", "start_offset": "0", "end_offset": "2048"})
            if calls["n"] == 2:
                raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b"temp"))
            if calls["n"] == 3:
                return FakeHTTPResponse({"start_offset": "2048", "end_offset": "2048"})
            return FakeHTTPResponse({"success": True})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch("time.sleep"):
            res = pfv.publish_feed_video("12345", "FAKE", self.video_path, state="draft")
        self.assertEqual(res["chunks_uploaded"], 1)
        self.assertEqual(calls["n"], 4)

    def test_inspect_video_status_detects_phase_error_while_processing(self):
        payload = {
            "status": {
                "video_status": "processing",
                "uploading_phase": {"status": "complete"},
                "processing_phase": {
                    "status": "not_started",
                    "error": {"message": "Resolution too low. Video must have a minimum resolution of 540p."},
                },
                "publishing_phase": {"status": "not_started"},
            }
        }
        summary = pfv.inspect_video_status(payload)
        self.assertEqual(summary["state"], "error")
        self.assertEqual(summary["phase_errors"][0]["phase"], "processing_phase")

    def test_verify_page_blocks_wrong_page_name(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResponse({"id": "123", "name": "Otra Pagina"})):
            with self.assertRaises(SystemExit) as ctx:
                pfv.verify_page("123", "FAKE_TOKEN", "El Otro Titular")
        self.assertIn("BLOQUEO DE SEGURIDAD", str(ctx.exception))

    def test_dry_run_never_touches_network_and_warns_comment_without_wait_ready(self):
        cmt_path = os.path.join(self.tmp.name, "comment.txt")
        with open(cmt_path, "w", encoding="utf-8") as f:
            f.write("Fuente verificada: BBC\n")

        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("No debe llamar a red")):
            buf = io.StringIO()
            argv = [
                "publish_facebook_video.py",
                "--mode", "reel",
                "--video", self.video_path,
                "--title", "Demo",
                "--description", "Texto de prueba",
                "--comment-file", cmt_path,
                "--state", "published",
                "--dry-run",
            ]
            with mock.patch("sys.argv", argv), mock.patch("sys.stdout", buf):
                pfv.main()
            out = json.loads(buf.getvalue())
            self.assertEqual(out["status"], "dry_run")
            self.assertEqual(out["expected_page_name"], "El Otro Titular")
            self.assertTrue(any("--wait-ready" in w for w in out["warnings"]))


if __name__ == "__main__":
    unittest.main()
