import unittest
from unittest.mock import Mock, patch

from app.state.plaud_cards import card_url, image_data


class CardTests(unittest.TestCase):
    def test_links_scoped_to_detail(self):
        url = "https://cdn.example.org/file"
        data = {"relation_content_mapping": {"c_1": url, "c_2": "http://bad"}}
        api = Mock(return_value={"data": data})
        self.assertEqual(card_url(api, "f_1", "c_1"), url)
        self.assertIsNone(card_url(api, "f_1", "c_2"))
        self.assertIsNone(card_url(api, "f_1", "c_3"))
        self.assertEqual(api.call_count, 3)

    def test_related_fallback(self):
        detail = {"objects": [{"object_type": "SUMMARY", "relation_content_ids": ["c_9"]}]}
        url = "https://cdn.example.org/file"
        api = Mock(side_effect=[{"data": detail}, {"data": {"url_map": {"c_9": url}}}])
        self.assertEqual(card_url(api, "f_1", "c_9"), url)

    def test_image_types_and_limit(self):
        self.assertTrue(image_data([b"\x89PNG\r\n\x1a\n"]).startswith("data:image/png;base64,"))
        with self.assertRaises(ValueError):
            image_data([b"<svg/>"])
        with patch("app.state.plaud_cards.MAX_BYTES", 5), self.assertRaises(ValueError):
            image_data([b"GIF", b"89a"])
