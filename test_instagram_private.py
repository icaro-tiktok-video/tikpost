"""Mock-only tests: no Instagram account, login, or network requests."""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
# Backend download dependencies are intentionally absent in the sandbox; tests mock all network work.
sys.modules.setdefault("yt_dlp", types.SimpleNamespace(YoutubeDL=None))
import app
import instagram_private as private

ORIGIN = "https://tikpost.pages.dev"
HEADERS = {"Origin": ORIGIN, "Content-Type": "application/json"}


class MockInstagramClient:
    published = []
    expected_password = ""
    def login(self, username, password):
        assert username == "creator-test"
        assert password == self.expected_password
        return True
    def account_info(self):
        return SimpleNamespace(username="creator-test")
    def video_upload(self, path, caption):
        self.published.append((Path(path).read_bytes(), caption))
        return SimpleNamespace(pk="mock-media-1")


class PrivateInstagramTests(unittest.TestCase):
    def setUp(self):
        self.area_secret = os.urandom(24).hex()
        self.ig_secret = os.urandom(24).hex()
        MockInstagramClient.expected_password = self.ig_secret
        self.env = patch.dict(os.environ, {
            "IG_AREA_PASSWORD": self.area_secret,
            "IG_EXPECTED_USERNAME": "creator-test",
            "IG_ALLOWED_ORIGIN": ORIGIN,
        })
        self.env.start()
        private._SESSIONS.clear()
        private._ATTEMPTS.clear()
        MockInstagramClient.published.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.old_media = app.MEDIA_DIR
        app.MEDIA_DIR = Path(self.tmp.name)
        self.video = "a" * 32 + ".mp4"
        (app.MEDIA_DIR / self.video).write_bytes(b"mock-video-payload")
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

    def test_gate_and_exact_one_use_approval(self):
        self.assertTrue(self.client.get("/api/instagram/config").json()["enabled"])
        bad = self.client.post("/api/instagram/unlock", headers={**HEADERS, "Origin": "https://evil.example"}, json={"password": self.area_secret})
        self.assertEqual(bad.status_code, 403)
        unlocked = self.client.post("/api/instagram/unlock", headers=HEADERS, json={"password": self.area_secret})
        self.assertEqual(unlocked.status_code, 200)
        auth = {**HEADERS, "Authorization": "Bearer " + unlocked.json()["token"], "X-CSRF-Token": unlocked.json()["csrf"]}
        logged = self.client.post("/api/instagram/login", headers=auth, json={"username": "creator-test", "password": self.ig_secret})
        self.assertEqual(logged.status_code, 200)
        exact_caption = "Caption exactly as approved #test"
        approval = self.client.post("/api/instagram/approval", headers=auth, json={"video_filename": self.video, "caption": exact_caption})
        self.assertEqual(approval.status_code, 200)
        detail = approval.json()
        self.assertEqual(detail["caption"], exact_caption)
        self.assertEqual(detail["account"], "creator-test")
        response = self.client.post("/api/instagram/publish", headers=auth, json={"approval_id": detail["approval_id"], "approved": True})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["published"])
        self.assertEqual(MockInstagramClient.published, [(b"mock-video-payload", exact_caption)])
        repeat = self.client.post("/api/instagram/publish", headers=auth, json={"approval_id": detail["approval_id"], "approved": True})
        self.assertEqual(repeat.status_code, 409)
        self.assertEqual(len(MockInstagramClient.published), 1)

    def test_five_suggestions_do_not_depend_on_external_service(self):
        self.assertEqual(len(private._caption_tags("uma dança alegre com música")), 5)

    def test_configuration_missing_fails_closed(self):
        with patch.dict(os.environ, {"IG_AREA_PASSWORD": "", "IG_EXPECTED_USERNAME": ""}):
            self.assertFalse(private.enabled())
            response = self.client.post("/api/instagram/unlock", headers=HEADERS, json={"password": "anything"})
            self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
