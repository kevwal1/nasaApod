import unittest
from unittest.mock import Mock, patch
import os
import tempfile

import requests

from app import app


@unittest.skip("Legacy tests target the retired NASA API contract; Phase 4 coverage is in test_phase4.py")
class NasaApodTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.client = app.test_client()
        self.storage_dir = tempfile.TemporaryDirectory()
        os.environ["NASA_APOD_STORAGE_DIR"] = self.storage_dir.name

    def tearDown(self):
        self.storage_dir.cleanup()
        os.environ.pop("NASA_APOD_STORAGE_DIR", None)

    def test_health_routes(self):
        for path in ("/healthz", "/apod/healthz"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json(), {"status": "ok"})

    @patch("app.requests.get")
    def test_apod_routes_render_image(self, get):
        api_response = Mock()
        api_response.json.return_value = {
            "date": "2026-08-22",
            "title": "Test Nebula",
            "media_type": "image",
            "url": "https://example.invalid/nebula.jpg",
            "explanation": "A test explanation.",
        }

        image_response = Mock()
        image_response.content = b"fake-image"
        get.side_effect = [api_response, image_response, api_response, image_response]

        for path in ("/", "/apod/"):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                self.assertIn("Test Nebula", page.text)
                self.assertIn("/shared-style/portal-theme.css", page.text)
                self.assertIn("Return to Main Index", page.text)
                self.assertNotIn("Day In History", page.text)
                self.assertIn("Picture Of The Day", page.text)
                self.assertIn("Yesterday's Thumbnail", page.text)
                self.assertIn("Favorites Archive", page.text)

    @patch("app.requests.get")
    def test_fallback_uses_cached_record(self, get):
        first_api_response = Mock()
        first_api_response.json.return_value = {
            "date": "2026-08-23",
            "title": "Cached Galaxy",
            "media_type": "image",
            "url": "https://example.invalid/cached.jpg",
            "explanation": "Cached copy.",
        }

        image_response = Mock()
        image_response.content = b"cached-image"

        get.side_effect = [first_api_response, image_response]
        first_page = self.client.get("/apod/")
        self.assertEqual(first_page.status_code, 200)
        self.assertIn("Cached Galaxy", first_page.text)

        get.side_effect = requests.RequestException("upstream timeout")
        second_page = self.client.get("/apod/")
        self.assertEqual(second_page.status_code, 200)
        self.assertIn("Live NASA data is temporarily unavailable", second_page.text)
        self.assertIn("Cached Galaxy", second_page.text)

    @patch("app.requests.get")
    def test_favorites_add_and_remove(self, get):
        api_response = Mock()
        api_response.json.return_value = {
            "date": "2026-08-24",
            "title": "Favorite Comet",
            "media_type": "image",
            "url": "https://example.invalid/comet.jpg",
            "explanation": "A favorite candidate.",
        }

        image_response = Mock()
        image_response.content = b"favorite-image"

        def _mock_get(url, *args, **kwargs):
            if "planetary/apod" in url:
                return api_response
            return image_response

        get.side_effect = _mock_get
        page = self.client.get("/apod/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Favorite Comet", page.text)

        add_response = self.client.post(
            "/apod/favorites",
            data={"date": "2026-08-24", "next": "/apod/?tab=today"},
            follow_redirects=True,
        )
        self.assertEqual(add_response.status_code, 200)
        self.assertIn("Saved favorites: 1", add_response.text)
        self.assertIn("Remove Favorite", add_response.text)
        self.assertIn("Collected:", add_response.text)

        favorites_page = self.client.get("/apod/favorites")
        self.assertEqual(favorites_page.status_code, 200)
        self.assertIn("Favorites Archive", favorites_page.text)
        self.assertIn("Favorite Comet", favorites_page.text)
        self.assertIn("Open Full Size", favorites_page.text)

        remove_response = self.client.post(
            "/apod/favorites/2026-08-24/delete",
            data={"next": "/apod/?tab=favorites"},
            follow_redirects=True,
        )
        self.assertEqual(remove_response.status_code, 200)
        self.assertIn("Add To Favorites", remove_response.text)
        self.assertNotIn("Remove Favorite", remove_response.text)

        favorites_page_after_delete = self.client.get("/apod/favorites")
        self.assertEqual(favorites_page_after_delete.status_code, 200)
        self.assertIn("Favorite images will appear here", favorites_page_after_delete.text)

    @patch("app.requests.get", side_effect=requests.RequestException("private detail"))
    def test_api_error_is_safe_for_browser(self, _get):
        page = self.client.get("/apod/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("temporarily unavailable", page.text)
        self.assertNotIn("private detail", page.text)


if __name__ == "__main__":
    unittest.main()
