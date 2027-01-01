import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

from app.state.cloud_files import merge_cloud_titles
from app.state.cloud_metadata import backfill, parse_text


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

    @patch("app.state.cloud_metadata.read_content", return_value="Notes")
    def test_preserve_local_text(self, read):
        objects = [dict(object_type=k, task_status=1, content_url=k) for k in ("TRANSCRIPT", "SUMMARY")]
        api = Mock(return_value={"data": {"objects": objects}})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "record.json"
            path.write_text('{"text":"local"}')
            for _ in range(2):
                backfill(api, path, {"id": "test"}, Counter())
            saved = json.loads(path.read_text())
            self.assertEqual(saved["text"], "local")
            self.assertEqual(saved["summary"], "Notes")
            self.assertEqual(read.call_count, 2)
            self.assertEqual(api.call_count, 2)

    def test_folder_and_tags(self):
        from app.state.cloud_metadata import organization

        stats = Counter()
        item = {"parent_folder": {"name": "Work"}, "tags": [{"name": "Call"}]}
        detail = {"node": {"folder": {"name": "Recording"}, "tags": ["Call"]}}
        self.assertEqual(organization(item, detail, stats), ["📁 Work", "Call"])
        self.assertEqual(organization({}, {"node": {"folder": {"name": "Recording"}}}, stats), [])
        self.assertEqual(organization({"tag_ids": ["12"]}, {}, stats), [])
        self.assertEqual(stats["unresolved_tags"], 1)

    def test_local_tags_and_limits(self):
        from app.state.cloud_metadata import merge_labels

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

    def test_existing_audio_sync(self):
        from app.state import cloud

        sid = "cloud_test"
        config = {"cloud_file_ids": {sid: "f_1"}}
        item = {"file_id": "f_1", "name": "Title", "duration_ms": 5000,
                "parent_folder": {"name": "Work"}, "tags": ["Call"]}
        detail = {"objects": [{"object_type": k, "task_status": 1, "content_url": k}
                              for k in ("SUMMARY", "TRANSCRIPT")]}

        def api(endpoint, **kwargs):
            return {"/file/simple/web": {"status": -1800907},
                    "/file-app/v4/recordings/all": {"data": {"items": [item]}},
                    "/file-app/v4/files/detail/f_1": {"data": detail}}[endpoint]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / (sid + ".mp3")
            audio.write_bytes(b"untouched")
            with patch.dict(cloud._cloud_state, logged_in=True, token="test"), patch.multiple(
                cloud, cloud_api=api, load_config=lambda: config, update_config=lambda fn: fn(config),
                get_recordings_dir=lambda: root, TRANSCRIPTS_DIR=root
            ), patch("app.state.cloud_metadata.read_content", side_effect=[
                '[{"content":"Hi","speaker":0,"start_time":0,"end_time":3}]', "Notes"
            ]) as read:
                result = cloud.download_cloud_recordings()
                self.assertEqual(result["files"][0]["status"], "exists")
                self.assertEqual(result["metadata"]["labels_added"], 2)
                self.assertEqual(config["recording_names"][sid], "Title")
                path = root / (sid + ".json")
                data = json.loads(path.read_text())
                self.assertEqual(data["summary"], "Notes")
                self.assertEqual(data["text"], "Hi")
                data.update(text="edited", tags=["Call"])
                path.write_text(json.dumps(data))
                config["recording_tags"][sid] = ["Call"]
                config["recording_names"][sid] = "local"
                cloud.download_cloud_recordings()
                self.assertEqual(config["recording_names"][sid], "local")
                self.assertEqual(json.loads(path.read_text()), data)
                self.assertEqual(read.call_count, 2)
                self.assertEqual(audio.read_bytes(), b"untouched")

    def test_native_versions(self):
        bodies = {
            "TRANSCRIPT": '[{"content":"original"}]',
            "POLISHED_TRANSCRIPT": '[{"content":"polished"}]',
            "SUMMARY": '{"data":{"markdown":"Cloud notes"}}',
            "OUTLINE": '[{"start_time":1000,"title":"Intro"}]',
            "MARK_MEMO": '[{"timestamp":2000,"mark_type":1,"picture_link":"private"}]',
        }
        objects = [dict(object_type=k, content_url=k, version_ms=1,
                        task_status=None if k == "MARK_MEMO" else "1") for k in bodies]
        detail = {"objects": objects, "meta": {"keywords": ["demo"]}}
        with tempfile.TemporaryDirectory() as tmp, patch(
            "app.state.cloud_metadata.read_content", side_effect=bodies.__getitem__
        ) as read:
            path = Path(tmp) / "record.json"
            path.write_text('{"text":"local", "summary":"edited"}')
            for _ in range(2):
                backfill(None, path, {}, Counter(), detail)
            self.assertEqual(read.call_count, 5)
            objects[2]["version_ms"] = 2
            bodies["SUMMARY"] = "[Agenda](example)"
            backfill(None, path, {}, Counter(), detail)
            self.assertEqual(read.call_count, 6)
            saved = json.loads(path.read_text())
            self.assertEqual(saved["text"], "local")
            self.assertEqual(saved["summary"], "edited")
            native = saved["plaud_native"]
            self.assertEqual(native["summary"], bodies["SUMMARY"])
            self.assertEqual(native["keywords"], ["demo"])
            self.assertEqual(native["polished_transcript"][0]["content"], "polished")
            self.assertEqual(native["outline"][0]["title"], "Intro")
            self.assertNotIn("picture_link", native["mark_memo"][0])

    def test_summary_formats(self):
        from app.state.cloud_metadata import summary_text

        for raw in ('[link](example)', '"quoted" paragraph', '# Notes'):
            self.assertEqual(summary_text(raw), raw)
        self.assertEqual(summary_text('{"data":{"markdown":"Cloud notes"}}'), "Cloud notes")
        self.assertEqual(summary_text('[{"content":"One"},{"text":"Two"}]'), "One\n\nTwo")
