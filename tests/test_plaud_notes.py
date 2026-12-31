import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from app.state import plaud_notes as notes


class NotesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = patch.multiple(notes, CACHE=self.root / "cache", STATE=self.root / "state")
        cfg.start()
        self.addCleanup(cfg.stop)
        self.config = {"cloud_file_ids": {"s": "f"}, "recording_names": {"s": "Meeting / Test"},
                       "plaud_notes_vault": str(self.root)}
        self.data = {"summary": "[](plaud://image?type=summaryCard&id=c_1) [](plaud://source?start_time=863270)",
                     "segments": [{"start": 2, "text": "Hi", "speaker": "S"}],
                     "speaker_names": {"S": "Alice"},
                     "plaud_native": {"keywords": ["sample"], "outline": [{"title": "Agenda", "start_time": 1000}],
                                      "polished_transcript": [{"content": "Hello"}]}}
        self.stats = Counter()

    def sync(self):
        notes.sync_note(object(), self.config, "s", self.data, self.stats)

    @patch("app.state.plaud_cards.get_card", return_value="data:image/gif;base64,R0lGODlh")
    def test_cache_and_export(self, get):
        self.sync()
        self.sync()
        get.assert_called_once()
        self.assertTrue(notes.cached_card(None, "f", "c_1"))
        self.assertIsNone(notes.cached_card(None, "other", "c_1"))
        note, = (self.root / "OpenPin").glob("*.md")
        asset, = (note.parent / "assets").glob("*.gif")
        text = note.read_text()
        for value in ("assets/" + asset.name, "00:14:23", "Alice", "Hello", "Agenda", "sample"):
            self.assertIn(value, text)
        self.assertNotIn("plaud://", text)
        self.assertEqual(self.stats["notes_unchanged"], 1)
        notes.clear_cards("f")
        self.assertIsNone(notes.cached_card(None, "f", "c_1"))
        self.assertTrue(asset.exists())

    def test_rename_and_edits(self):
        self.data["summary"] = "One"
        self.sync()
        note, = (self.root / "OpenPin").glob("*.md")
        self.config["recording_names"]["s"] = "Changed"
        self.sync()
        self.assertIn("# Changed", note.read_text())
        note.write_text("Personal")
        self.sync()
        self.assertEqual(note.read_text(), "Personal")
        self.assertEqual(self.stats["notes_edited"], 1)

    @patch("app.state.plaud_cards.get_card", side_effect=TimeoutError)
    def test_unavailable_card_and_disabled_export(self, get):
        self.config.pop("plaud_notes_vault")
        self.sync()
        self.assertFalse((self.root / "OpenPin").exists())
        self.config["plaud_notes_vault"] = str(self.root)
        self.sync()
        self.assertEqual(self.stats["notes_saved"], 1)
        self.assertEqual(self.stats["cards_unavailable"], 2)

    def test_symlink(self):
        (self.root / "OpenPin").symlink_to(self.root)
        self.data["summary"] = "Text"
        with self.assertRaises(ValueError):
            self.sync()
