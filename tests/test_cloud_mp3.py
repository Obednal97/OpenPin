"""Regression tests for the bundled player's Ogg requests and the MCP library."""

from types import SimpleNamespace
from unittest.mock import patch


def test_cloud_mp3(tmp_path, monkeypatch):
    from app.routes import core, recordings

    for module in (core, recordings):
        monkeypatch.setattr(module, "get_all_recordings_dirs", lambda: [tmp_path])
    monkeypatch.setattr(recordings, "load_config", lambda: {})
    monkeypatch.setattr(recordings, "TRANSCRIPTS_DIR", tmp_path)
    monkeypatch.setattr(recordings.speakers, "profile_name", lambda: "")
    monkeypatch.setattr(recordings.redownload_backup, "list_redownload_backups", lambda: [])
    audio = tmp_path / "cloud_test.mp3"
    audio.write_bytes(b"ID3")
    with patch.object(recordings.subprocess, "run", return_value=SimpleNamespace(stdout=b"estimated duration: 12.34 sec")):
        rows = [r for r in recordings.collect_recordings() if r["session_id"] == audio.stem]
    assert len(rows) == 1
    assert rows[0]["ogg_path"] == str(audio)
    assert rows[0]["duration"] == 12.3

    monkeypatch.setattr(core, "request", SimpleNamespace(args={"format": "m4a"}))
    monkeypatch.setattr(core, "send_file", lambda path, mimetype: (path, mimetype))
    assert core.serve_audio("cloud_test.ogg") == (str(audio.resolve()), "audio/mpeg")

    audio.with_suffix(".ogg").write_bytes(b"OggS")
    rows = [r for r in recordings.collect_recordings() if r["session_id"] == audio.stem]
    assert len(rows) == 1
    assert rows[0]["ogg_path"].endswith(".ogg")
