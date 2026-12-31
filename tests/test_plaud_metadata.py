import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

from app.state.cloud_files import merge_cloud_titles
from scripts.import_plaud_metadata import backfill, parse_text


class MetadataTest(unittest.TestCase):
    def test_titles(self):
        config = {"recording_names": {"a": "local"}, "deleted_ids": ["b"]}
        merge_cloud_titles(config, dict(a="remote", b="deleted", c="One", d="Two"))
        config["recording_names"]["c"] = "edited"
        merge_cloud_titles(config, dict(c="New", d="A / B: C"))
        self.assertEqual(config["recording_names"], dict(a="local", c="edited", d="A / B: C"))

    def test_ms(self):
        raw = '[{"content":"Hi","speaker":0,"start_time":1000,"end_time":3000}]'
        segment = parse_text(raw, 5)["segments"][0]
        self.assertEqual(segment, dict(text="Hi", speaker="Speaker 0", start=1, end=3))

    @patch("scripts.import_plaud_metadata.read_content", return_value="Notes")
    def test_preserve_local_text(self, read):
        objects = [dict(object_type=k, task_status=1, content_url=k) for k in ("TRANSCRIPT", "SUMMARY")]
        api = Mock(return_value={"data": {"objects": objects}})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "record.json"
            path.write_text('{"text":"local"}')
            for _ in range(2):
                backfill(api, path, {"id": "test"}, Counter())
            self.assertEqual(json.loads(path.read_text()), dict(text="local", summary="Notes"))
            read.assert_called_once_with("SUMMARY")
            api.assert_called_once()
