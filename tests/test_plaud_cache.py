import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from app.state import plaud_cache as cache


class CardCacheTest(unittest.TestCase):
    def test_offline(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cache, "CACHE", Path(tmp) / "cache"), patch(
            "app.state.plaud_cards.get_card", return_value="data:image/gif;base64,R0lGODlh"
        ) as get:
            stats = Counter()
            data = {"summary": "[](plaud://image?type=summaryCard&id=c_1)"}
            cfg = {"cloud_file_ids": {"s": "f"}}
            for _ in range(2):
                cache.cache_images(object(), cfg, "s", data, stats)
            get.assert_called_once()
            self.assertEqual(stats["cards_ready"], 2)
            self.assertTrue(cache.cached_card(None, "f", "c_1"))
            self.assertIsNone(cache.cached_card(None, "other", "c_1"))
            cache.clear_cards("f")
            self.assertIsNone(cache.cached_card(None, "f", "c_1"))
