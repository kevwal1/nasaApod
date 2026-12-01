import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from app import app


class RouteRegressionTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory()
        os.environ["NASA_APOD_STORAGE_DIR"] = self.storage.name
        os.makedirs(os.path.join(self.storage.name, "images"))
        with open(os.path.join(self.storage.name, "images", "known.jpg"), "wb") as stream:
            stream.write(b"legacy-media")
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        record = {"date": "2026-11-30", "title": "Known APOD", "media_type": "image", "url": "https://assets.example.test/known.jpg", "explanation": "Known explanation", "retrieved_at": now, "local_image": "images/known.jpg", "source": "nasa-wordpress-apod-basic"}
        yesterday = dict(record, date="2026-11-29", title="Yesterday APOD")
        favorite = dict(record, date="2026-08-27", title="Saved Favorite", original_date="2026-08-27", collected_at=now)
        for name, value in (("current_apod.json", record), ("yesterday_apod.json", yesterday), ("favorites.json", {"2026-08-27": favorite})):
            with open(os.path.join(self.storage.name, name), "w", encoding="utf-8") as stream:
                json.dump(value, stream)
        app.config.update(TESTING=True)
        self.client = app.test_client()

    def tearDown(self):
        self.storage.cleanup()
        os.environ.pop("NASA_APOD_STORAGE_DIR", None)

    def test_routes_and_status_do_not_fetch_when_cache_is_fresh(self):
        for path in ("/apod/", "/apod/healthz", "/apod/status"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
        page = self.client.get("/apod/")
        self.assertIn("Known APOD", page.text)
        self.assertIn("Yesterday APOD", page.text)
        self.assertIn("Saved Favorite", page.text)

    @patch("app._shared_refresh_lock")
    def test_fresh_page_is_read_only_and_does_not_acquire_refresh_lock(self, lock):
        response = self.client.get("/apod/")
        self.assertEqual(response.status_code, 200)
        lock.assert_not_called()

    def test_invalid_yesterday_is_not_rendered(self):
        path = os.path.join(self.storage.name, "yesterday_apod.json")
        with open(path, "w", encoding="utf-8") as stream:
            json.dump({"date": "2026-11-20", "title": "Wrong", "media_type": "image", "local_image": "images/known.jpg"}, stream)
        page = self.client.get("/apod/")
        self.assertNotIn("Wrong", page.text)

    @patch("app.requests.get")
    def test_favorite_media_uses_staged_validation(self, get):
        import app as app_module

        bad = Mock()
        bad.headers = {"Content-Type": "image/jpeg"}
        bad.raise_for_status.return_value = None
        bad.iter_content.return_value = [b"not-an-image"]
        get.return_value = bad
        record = {"date": "2026-11-30", "title": "Candidate", "media_type": "image", "url": "https://assets.example.test/candidate.jpg"}
        app_module._persist_favorite_image(record)
        self.assertNotIn("local_image", record)
        self.assertFalse(any(name.startswith(".stage-") for name in os.listdir(os.path.join(self.storage.name, "images"))))

    def test_existing_favorite_media_is_not_rewritten(self):
        import app as app_module

        record = {"date": "2026-11-30", "title": "Candidate", "media_type": "image", "url": "https://assets.example.test/candidate.jpg", "local_image": "images/known.jpg"}
        with open(os.path.join(self.storage.name, "images", "known.jpg"), "rb") as stream:
            before = stream.read()
        with patch("app.requests.get") as get:
            app_module._persist_favorite_image(record)
            get.assert_not_called()
        with open(os.path.join(self.storage.name, "images", "known.jpg"), "rb") as stream:
            self.assertEqual(stream.read(), before)


if __name__ == "__main__":
    unittest.main()
