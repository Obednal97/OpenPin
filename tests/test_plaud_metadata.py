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

    def test_folder_and_tags(self):
        from scripts.import_plaud_metadata import organization

        stats = Counter()
        item = {"parent_folder": {"name": "Work"}, "tags": [{"name": "Call"}]}
        detail = {"node": {"folder": {"name": "Recording"}, "tags": ["Call"]}}
        self.assertEqual(organization(item, detail, stats), ["📁 Work", "Call"])
        self.assertEqual(organization({}, {"node": {"folder": {"name": "Recording"}}}, stats), [])
        self.assertEqual(organization({"tag_ids": ["12"]}, {}, stats), [])
        self.assertEqual(stats["unresolved_tags"], 1)

    def test_local_tags_and_limits(self):
        from scripts.import_plaud_metadata import merge_labels

        config = {"recording_tags": {"sid": ["Local"]}}
        stats = Counter()
        for _ in range(2):
            result = merge_labels(config, "sid", ["LOCAL", "📁 Work", "a" * 41], ["Old"], stats)
            self.assertEqual(result, ["Local", "Old", "📁 Work"])
        self.assertEqual(stats["labels_added"], 1)
        self.assertEqual(stats["invalid_labels"], 2)
        result = merge_labels(config, "sid", list(map(str, range(18))), [], stats)
        self.assertEqual(len(result), 20)
        self.assertEqual(stats["over_limit"], 1)
