"""Backfill metadata without downloading audio. Run with Open Pin closed."""

from app.state.cloud_metadata import sync_metadata


def main():
    from app.state import cloud
    from app.state.cloud_files import list_recordings, recording_key
    from app.utils.paths import validate_session_id

    cloud.load_cloud_token()
    if not cloud.is_logged_in():
        raise SystemExit("Sign in to Plaud in Open Pin first")
    raw = {}
    files, migrated = list_recordings(cloud.cloud_api, on_item=raw.__setitem__)
    if not migrated:
        raise SystemExit("This importer requires Plaud 4.0")
    index = {recording_key(f["id"]): f for f in files}
    config = cloud.load_config()
    root = cloud.get_recordings_dir()
    matched = {}
    for sid, fid in config.get("cloud_file_ids", {}).items():
        if not sid.startswith("cloud_") or sid in config.get("deleted_ids", []):
            continue
        validate_session_id(sid)
        item = index.get(recording_key(fid))
        if item and any((root / (sid + ext)).is_file() for ext in (".mp3", ".ogg")):
            matched[sid] = item
    print(sync_metadata(cloud, matched, raw))


if __name__ == "__main__":
    main()
