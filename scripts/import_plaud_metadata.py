"""Optional one-shot backfill. Run with Open Pin closed: python -m scripts.import_plaud_metadata."""

import gzip
import io
import json
import math
from collections import Counter
from urllib.parse import quote, urlsplit

LIMIT = 16 * 1024 * 1024


def read_content(url):
    import requests

    if urlsplit(url).scheme != "https":
        raise ValueError("Invalid content URL")
    with requests.get(url, stream=True, timeout=30, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("Content unavailable")
        buf = bytearray()
        for chunk in response.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > LIMIT:
                raise ValueError("Content too large")
    if buf.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(buf)) as stream:
            buf = stream.read(LIMIT + 1)
        if len(buf) > LIMIT:
            raise ValueError("Content too large")
    return buf.decode("utf-8-sig").strip()


def parse_text(raw, duration):
    payload = json.loads(raw)
    items = payload
    if isinstance(payload, dict):
        items = payload.get("segments") or payload.get("transcript") or payload.get("data")
    if not isinstance(items, list):
        return {}
    segments = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = item.get("content") or item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        speaker = item.get("speaker")
        label = f"Speaker {speaker}" if isinstance(speaker, int) else str(speaker or "")
        start, end = item.get("start_time"), item.get("end_time")
        segments.append(dict(text=text.strip(), speaker=label, start=start, end=end))
    if not segments:
        return {}
    result = {"text": "\n".join(s["text"] for s in segments), "duration": duration, "provider": "plaud"}
    if isinstance(payload, dict) and isinstance(payload.get("language"), str):
        result["language"] = payload["language"]
    if duration and all(isinstance(s["start"], (int, float)) and isinstance(s["end"], (int, float))
                        and 0 <= s["start"] <= s["end"] and math.isfinite(s["end"]) for s in segments):
        last = max(s["end"] for s in segments)
        scale = 1000 if last > duration + 2 else 1
        if last / scale <= duration + 2:
            for s in segments:
                s["start"] /= scale
                s["end"] /= scale
            result["segments"] = segments
    return result


def summary_text(raw):
    if raw.startswith(("{", "[", '"')):
        value = json.loads(raw)
        if isinstance(value, dict):
            value = value.get("ai_content") or value.get("summary") or value.get("content")
        return value.strip() if isinstance(value, str) else ""
    return raw.strip()


def payload(api, obj):
    url = obj.get("content_url")
    cid = obj.get("content_id")
    if not url and cid:
        r = api("/file-app/v4/files/content/url", method="POST", json_body={"content_ids": [cid]})
        url = r["data"]["url_map"][cid]
    return read_content(url)


def backfill(api, path, item, stats):
    from app.utils.fileio import atomic_write

    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    wants_text = not (data.get("text") or data.get("segments"))
    if not wants_text and data.get("summary"):
        return
    reply = api("/file-app/v4/files/detail/" + quote(item["id"], safe=""))
    objects = reply["data"]["objects"]
    additions = {}
    for kind in ("TRANSCRIPT", "SUMMARY"):
        if (kind == "TRANSCRIPT" and not wants_text) or (kind == "SUMMARY" and data.get("summary")):
            continue
        candidates = [o for o in objects if o.get("object_type") == kind and o.get("task_status") == 1]
        if kind == "SUMMARY":
            candidates.sort(key=lambda o: not str(o.get("content_id")).startswith("auto_sum:"))
        for obj in candidates:
            try:
                raw = payload(api, obj)
                if kind == "TRANSCRIPT":
                    parsed = parse_text(raw, item["duration"])
                    if parsed:
                        additions.update(parsed)
                        break
                else:
                    summary = summary_text(raw)
                    if summary:
                        additions["summary"] = summary
                        break
            except Exception:
                stats["content_errors"] += 1
    if not (data.get("text") or data.get("segments") or additions.get("text")):
        stats["missing_transcript"] += 1
        return
    if additions:
        for key, value in additions.items():
            if not data.get(key):
                data[key] = value
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))
        stats["transcripts_added"] += int("text" in additions)
        stats["summaries_added"] += int("summary" in additions)


def main():
    from app.state import cloud
    from app.state.cloud_files import list_recordings, merge_cloud_titles, recording_key
    from app.utils.paths import validate_session_id

    cloud.load_cloud_token()
    if not cloud.is_logged_in():
        raise SystemExit("Sign in to Plaud in Open Pin first")
    files, migrated = list_recordings(cloud.cloud_api)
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
    titles = {sid: f["filename"] for sid, f in matched.items() if f["filename"] != f["id"]}
    if titles:
        cloud.update_config(lambda c: merge_cloud_titles(c, titles))
    stats = Counter(matched=len(matched), cloud_titles=len(titles))
    print(dict(stats), flush=True)
    for sid, item in matched.items():
        try:
            path = cloud.TRANSCRIPTS_DIR / (sid + ".json")
            if path.is_symlink():
                raise ValueError("Unexpected link")
            backfill(cloud.cloud_api, path, item, stats)
        except Exception as exc:
            stats[type(exc).__name__] += 1
    print(dict(stats))


if __name__ == "__main__":
    main()
