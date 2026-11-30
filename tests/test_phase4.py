import unittest
from datetime import date
from unittest.mock import Mock, patch

from nasa_api import AcquisitionError, NasaApodClient, normalize


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "date": "2026-11-30",
            "title": "Supermoon Before Star Cluster",
            "media_type": "image",
            "url": "https://science.nasa.gov/image-article/apod/",
            "permalink": "https://science.nasa.gov/image-article/apod/",
            "hdurl": "https://assets.science.nasa.gov/apod.jpg?w=3200",
            "explanation": "<strong>Explanation:</strong> A <a href='https://example.test'>moon</a>.",
            "copyright": "<a href='https://example.test'>NASA</a>",
            "credit": "NASA",
        }

    @patch("nasa_api.socket.getaddrinfo", return_value=[(None, None, None, None, ("8.8.8.8", 0))])
    def test_normalization_maps_media_and_strips_html(self, _dns):
        result = normalize([self.payload])
        self.assertEqual(result["url"], self.payload["hdurl"])
        self.assertEqual(result["permalink"], self.payload["permalink"])
        self.assertEqual(result["source"], "nasa-wordpress-apod-basic")
        self.assertEqual(result["explanation"], "Explanation: A moon.")

    def test_logo_payload_is_rejected(self):
        self.payload["title"] = "NASA Science"
        with self.assertRaises(AcquisitionError) as error:
            normalize(self.payload)
        self.assertEqual(error.exception.category, "invalid_upstream")

    @patch("nasa_api.socket.getaddrinfo", return_value=[(None, None, None, None, ("8.8.8.8", 0))])
    def test_requested_date_is_verified(self, _dns):
        with self.assertRaises(AcquisitionError) as error:
            normalize(self.payload, date(2026, 11, 29))
        self.assertEqual(error.exception.category, "wrong_date")

    @patch("nasa_api.socket.getaddrinfo", return_value=[(None, None, None, None, ("8.8.8.8", 0))])
    def test_video_source_is_extracted_without_rendering_html(self, _dns):
        self.payload.update({
            "media_type": "video",
            "url": "https://science.nasa.gov/image-article/video/",
            "basic_html": '<video><source src="https://video.example.test/apod.mp4"></video>',
        })
        result = normalize(self.payload)
        self.assertEqual(result["video_url"], "https://video.example.test/apod.mp4")
        self.assertNotIn("<video>", result["explanation"])

    @patch("nasa_api.socket.getaddrinfo", return_value=[(None, None, None, None, ("10.0.0.2", 0))])
    def test_private_media_host_is_rejected(self, _dns):
        with self.assertRaises(AcquisitionError) as error:
            normalize(self.payload)
        self.assertEqual(error.exception.category, "unsafe_url")

    @patch("nasa_api.socket.getaddrinfo", return_value=[(None, None, None, None, ("8.8.8.8", 0))])
    @patch("nasa_api.requests.get")
    def test_exact_date_uses_path_endpoint_and_object_shape(self, get, _dns):
        response = Mock()
        response.content = b"{}"
        response.json.return_value = self.payload
        response.raise_for_status.return_value = None
        response.is_redirect = False
        response.is_permanent_redirect = False
        get.return_value = response
        result = NasaApodClient().for_date(date(2026, 11, 30))
        self.assertEqual(result["date"], "2026-11-30")
        self.assertIn("/261130", get.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
