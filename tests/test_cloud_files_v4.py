import unittest
from unittest.mock import Mock

from app.state.cloud_files import audio_url, list_recordings, recording_key


class CloudFilesTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(list_recordings(Mock(return_value={"data_list": []})), ([], False))

    def test_legacy(self):
        files = [{"id": "one"}]
        for key in ("data_file_list", "data_list"):
            self.assertEqual(list_recordings(Mock(return_value={key: files})), (files, False))
        self.assertEqual(audio_url(Mock(return_value={"temp_url_opus": "url"}), "one", False), "url")

    def test_errors_are_not_empty(self):
        for reply in ({}, {"status": -5}, {"status": -5, "data_list": []}, None):
            with self.assertRaises(ValueError):
                list_recordings(Mock(return_value=reply))

    def test_migration_and_pagination(self):
        item = {"file_id": "of_1", "name": "test", "duration_ms": 2300, "created_at_show_ms": 5000}
        api = Mock(side_effect=[
            {"status": -1800907},
            {"status": 0, "data": {"items": [item], "next_cursor": "x"}},
            {"status": 0, "data": {"items": [item, {"file_id": "of_2"}]}},
        ])
        files, migrated = list_recordings(api)
        self.assertTrue(migrated)
        self.assertEqual(len(files), 2)
        self.assertEqual(files[0], {"id": "of_1", "filename": "test", "duration": 2.3, "start_time": 5})
        self.assertEqual(api.call_args.kwargs["params"]["cursor"], "x")

    def test_v4_errors(self):
        for page in ({"status": -7}, {"data": {}}, {"data": {"items": [], "next_cursor": "x"}}):
            with self.assertRaises(ValueError):
                list_recordings(Mock(side_effect=[{"status": -1800907}, page, page]))

    def test_prefer_transcoded(self):
        objects = [{"object_type": "AUDIO", "content_url": "https://example.org/raw"},
                   {"object_type": "AUDIO_TRANSCODED", "content_id": "a"}]
        api = Mock(side_effect=[{"data": {"objects": objects}}, {"data": {"url_map": {"a": "https://example.org/mp3"}}}])
        self.assertEqual(audio_url(api, "a/b", True), "https://example.org/mp3")
        self.assertTrue(api.call_args_list[0].args[0].endswith("a%2Fb"))
        self.assertEqual(api.call_args.kwargs["json_body"], {"content_ids": ["a"]})

    def test_no_audio(self):
        self.assertIsNone(audio_url(Mock(return_value={"data": {"objects": []}}), "f", True))

    def test_migrated_identity(self):
        self.assertEqual(recording_key("of_123"), recording_key("123"))
        self.assertNotEqual(recording_key("f_123"), recording_key("123"))
