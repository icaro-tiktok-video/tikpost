"""Mock-only tests: never log in to Instagram or send a real publication."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
# Download code is not exercised here, so keep backend import network-free.
sys.modules.setdefault("yt_dlp", types.SimpleNamespace(YoutubeDL=None))
import app
import instagram_private as private

ORIGIN = "https://tikpost.pages.dev"
HEADERS = {"Origin": ORIGIN, "Content-Type": "application/json"}


class MockInstagramClient:
    published = []
    expected_password = ""
    def __init__(self):
        self.username = ""
    def login(self, username, password):
        assert password == self.expected_password
        self.username = username.lstrip("@").lower()
        self.password = password
        return True
    def account_info(self):
        return SimpleNamespace(username=self.username)
    def clip_upload(self, path, caption):
        self.published.append((Path(path).read_bytes(), caption, str(path)))
        return SimpleNamespace(pk="mock-reel-1")


class PrivateInstagramTests(unittest.TestCase):
    def setUp(self):
        self.area_secret = os.urandom(24).hex()
        self.ig_secret = os.urandom(24).hex()
        MockInstagramClient.expected_password = self.ig_secret
        self.env = patch.dict(os.environ, {
            "IG_AREA_PASSWORD": self.area_secret,
            "IG_ALLOWED_ORIGIN": ORIGIN,
        }, clear=False)
        self.env.start()
        os.environ.pop("IG_EXPECTED_USERNAME", None)
        private._SESSIONS.clear()
        private._ATTEMPTS.clear()
        MockInstagramClient.published.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.old_media = app.MEDIA_DIR
        app.MEDIA_DIR = Path(self.tmp.name)
        self.video = "a" * 32 + ".mp4"
        (app.MEDIA_DIR / self.video).write_bytes(b"processed-mock-video")
        self.client = TestClient(app.app)
        self.client_fake = patch.dict(sys.modules, {"instagrapi": types.SimpleNamespace(Client=MockInstagramClient)})
        self.client_fake.start()

    def tearDown(self):
        self.client_fake.stop()
        self.client.close()
        app.MEDIA_DIR = self.old_media
        self.tmp.cleanup()
        self.env.stop()
        private._SESSIONS.clear()
        private._ATTEMPTS.clear()

    def unlock_and_login(self, username="creator_test"):
        unlocked = self.client.post("/api/instagram/unlock", headers=HEADERS, json={"password": self.area_secret})
        self.assertEqual(unlocked.status_code, 200, unlocked.text)
        auth = {**HEADERS, "Authorization": "Bearer " + unlocked.json()["token"], "X-CSRF-Token": unlocked.json()["csrf"]}
        logged = self.client.post("/api/instagram/login", headers=auth, json={"username": username, "password": self.ig_secret})
        self.assertEqual(logged.status_code, 200, logged.text)
        return auth, logged.json()

    def test_gate_exact_preview_processed_file_and_one_use_reel_approval(self):
        self.assertTrue(self.client.get("/api/instagram/config").json()["enabled"])
        bad = self.client.post("/api/instagram/unlock", headers={**HEADERS, "Origin": "https://evil.example"}, json={"password": self.area_secret})
        self.assertEqual(bad.status_code, 403)
        auth, logged = self.unlock_and_login("@creator_test")
        self.assertEqual(logged["account"], "creator_test")
        self.assertIsNone(next(iter(private._SESSIONS.values()))["client"].password)
        caption = "Caption exactly as approved #music #reels"
        approval = self.client.post("/api/instagram/approval", headers=auth, json={"video_filename": self.video, "caption": caption})
        self.assertEqual(approval.status_code, 200, approval.text)
        detail = approval.json()
        self.assertEqual(detail["caption"], caption)
        self.assertEqual(detail["account"], "creator_test")
        self.assertEqual(detail["video_filename"], self.video)
        response = self.client.post("/api/instagram/publish", headers=auth, json={"approval_id": detail["approval_id"], "approved": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["account"], "creator_test")
        self.assertEqual(MockInstagramClient.published, [(b"processed-mock-video", caption, str(app.MEDIA_DIR / self.video))])
        repeat = self.client.post("/api/instagram/publish", headers=auth, json={"approval_id": detail["approval_id"], "approved": True})
        self.assertEqual(repeat.status_code, 409)
        self.assertEqual(len(MockInstagramClient.published), 1)

    def test_caption_is_bound_and_video_mutation_is_rejected(self):
        auth, _ = self.unlock_and_login()
        approval = self.client.post("/api/instagram/approval", headers=auth, json={"video_filename": self.video, "caption": "exact"}).json()
        (app.MEDIA_DIR / self.video).write_bytes(b"different video")
        result = self.client.post("/api/instagram/publish", headers=auth, json={"approval_id": approval["approval_id"], "approved": True})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(MockInstagramClient.published, [])

    def test_missing_csrf_and_wrong_origin_fail_closed(self):
        auth, _ = self.unlock_and_login()
        no_csrf = dict(auth); no_csrf.pop("X-CSRF-Token")
        result = self.client.post("/api/instagram/approval", headers=no_csrf, json={"video_filename": self.video, "caption": "x"})
        self.assertEqual(result.status_code, 403)
        wrong = dict(auth); wrong["Origin"] = "https://evil.example"
        result = self.client.post("/api/instagram/approval", headers=wrong, json={"video_filename": self.video, "caption": "x"})
        self.assertEqual(result.status_code, 403)

    def test_username_is_selected_at_login_then_bound_to_exact_session_account(self):
        auth, logged = self.unlock_and_login("chosen.creator")
        self.assertEqual(logged["account"], "chosen.creator")
        approval = self.client.post("/api/instagram/approval", headers=auth, json={"video_filename": self.video, "caption": "approved"}).json()
        session = next(iter(private._SESSIONS.values()))
        session["client"].username = "other.creator"
        result = self.client.post("/api/instagram/publish", headers=auth, json={"approval_id": approval["approval_id"], "approved": True})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(MockInstagramClient.published, [])

    def test_five_suggestions_and_missing_configuration_fail_closed(self):
        self.assertEqual(len(private._caption_tags("uma dança alegre com música")), 5)
        with patch.dict(os.environ, {"IG_AREA_PASSWORD": "", "IG_ALLOWED_ORIGIN": ""}):
            self.assertFalse(private.enabled())
            response = self.client.post("/api/instagram/unlock", headers=HEADERS, json={"password": "anything"})
            self.assertEqual(response.status_code, 403)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class MetadataProcessingTests(unittest.TestCase):
    def test_common_metadata_stripped_and_approved_artifact_is_same_processed_mp4(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, clean = root / "source.mp4", root / "clean.mp4"
            make = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1:r=10",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-metadata", "title=private-title-marker", "-metadata", "comment=private-comment-marker",
                    "-metadata", "creation_time=2025-05-04T03:02:01Z", "-c:v", "libx264", "-c:a", "aac", str(source)]
            subprocess.run(make, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            app.strip_common_metadata(source, clean)
            self.assertTrue(clean.is_file())
            self.assertGreater(clean.stat().st_size, 0)
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(clean)], check=True, capture_output=True, text=True)
            metadata = json.loads(probe.stdout)
            tags = {k.lower(): str(v).lower() for obj in [metadata.get("format", {}), *metadata.get("streams", [])] for k, v in (obj.get("tags") or {}).items()}
            self.assertNotIn("private-title-marker", str(tags))
            self.assertNotIn("private-comment-marker", str(tags))
            self.assertNotIn("creation_time", tags)
            self.assertTrue(any(st.get("codec_name") == "h264" for st in metadata.get("streams", [])))
            self.assertTrue(any(st.get("codec_name") == "aac" for st in metadata.get("streams", [])))

            # Approval hashes the file in MEDIA_DIR, which is precisely the processed MP4.
            old_media = app.MEDIA_DIR
            app.MEDIA_DIR = root
            try:
                filename = "b" * 32 + ".mp4"
                clean.rename(root / filename)
                private._SESSIONS.clear(); private._ATTEMPTS.clear(); MockInstagramClient.published.clear()
                env = patch.dict(os.environ, {"IG_AREA_PASSWORD": "metadata-test", "IG_ALLOWED_ORIGIN": ORIGIN})
                env.start()
                try:
                    MockInstagramClient.expected_password = "metadata-password"
                    fake_client = patch.dict(sys.modules, {"instagrapi": types.SimpleNamespace(Client=MockInstagramClient)})
                    fake_client.start()
                    client = TestClient(app.app)
                    try:
                        unlock = client.post("/api/instagram/unlock", headers=HEADERS, json={"password": "metadata-test"}).json()
                        auth = {**HEADERS, "Authorization": "Bearer " + unlock["token"], "X-CSRF-Token": unlock["csrf"]}
                        client.post("/api/instagram/login", headers=auth, json={"username": "creator_test", "password": "metadata-password"}).raise_for_status()
                        exact_bytes = (root / filename).read_bytes()
                        draft = client.post("/api/instagram/approval", headers=auth, json={"video_filename": filename, "caption": "exact processed caption"}).json()
                        posted = client.post("/api/instagram/publish", headers=auth, json={"approval_id": draft["approval_id"], "approved": True})
                        self.assertEqual(posted.status_code, 200, posted.text)
                        self.assertEqual(MockInstagramClient.published[0][0], exact_bytes)
                    finally:
                        client.close()
                        fake_client.stop()
                finally:
                    env.stop(); private._SESSIONS.clear(); private._ATTEMPTS.clear()
            finally:
                app.MEDIA_DIR = old_media


if __name__ == "__main__":
    unittest.main(verbosity=2)
