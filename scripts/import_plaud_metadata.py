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


def organization(item, detail, stats):
    """Prefer the user-visible folder over Plaud's per-recording container."""
    node = detail.get("node") or {}
    meta = detail.get("meta") or {}
    labels = []
    folder = node.get("display_folder") or item.get("parent_folder") or item.get("display_folder")
    name = folder.get("name") if isinstance(folder, dict) else folder
    if isinstance(name, str) and name.strip():
        labels.append("📁 " + name.strip())
        stats["with_folder"] += 1
    elif folder or item.get("parent_folder_id"):
        stats["unresolved_folder"] += 1
    tags = []
    ids = set()
    for source in (item, node, meta, detail):
        for key in ("tag_ids", "filetag_id_list"):
            values = source.get(key)
            if isinstance(values, list):
                ids.update(str(v) for v in values)
        for key in ("tags", "tag_list", "filetags", "tag_names"):
            values = source.get(key)
            if not isinstance(values, list):
                continue
            for value in values:
                if isinstance(value, dict):
                    tag = value.get("name") or value.get("tag_name")
                    if not tag and value.get("id"):
                        ids.add(str(value["id"]))
                else:
                    tag = value
                if isinstance(tag, str) and tag.strip():
                    tags.append(tag.strip())
    tags = [t for t in tags if t not in ids]
    if tags:
        stats["with_tags"] += 1
    elif ids:
        stats["unresolved_tags"] += 1
    return list(dict.fromkeys(labels + tags))


def merge_labels(config, sid, labels, old, stats):
    from app.utils.tags import MAX_TAGS_PER_RECORDING, normalise_tag
    from app.utils.constants import DEFAULT_TAGS

    current = list(config.get("recording_tags", {}).get(sid, []))
    custom = config.setdefault("custom_tags", [])
    for raw in old + labels:
        try:
            tag = normalise_tag(raw, current + DEFAULT_TAGS + custom)
        except ValueError:
            stats["invalid_labels"] += 1
            continue
        if tag in current:
            continue
        if len(current) >= MAX_TAGS_PER_RECORDING:
            stats["over_limit"] += 1
            continue
        current.append(tag)
        if tag not in DEFAULT_TAGS + custom:
            custom.append(tag)
        if raw in labels:
            stats["labels_added"] += 1
    config.setdefault("recording_tags", {})[sid] = current
    return current


def import_labels(cloud, sid, path, labels, stats):
    from app.utils.fileio import atomic_write

    if not labels:
        return
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    old = data.get("tags") or []
    merged = []

    def apply(config):
        merged.extend(merge_labels(config, sid, labels, old, stats))

    cloud.update_config(apply)
    if path.exists() and merged != old and set(old).issubset(merged):
        data["tags"] = merged
        atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))
    elif not set(old).issubset(merged):
        stats["mirror_skipped"] += 1


def backfill(api, path, item, stats, detail=None):
    from app.utils.fileio import atomic_write

    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    wants_text = not (data.get("text") or data.get("segments"))
    if not wants_text and data.get("summary"):
        return
    if detail is None:
        detail = api("/file-app/v4/files/detail/" + quote(item["id"], safe=""))["data"]
    objects = detail["objects"]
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
    titles = {sid: f["filename"] for sid, f in matched.items() if f["filename"] != f["id"]}
    if titles:
        cloud.update_config(lambda c: merge_cloud_titles(c, titles))
    stats = Counter(with_folder=0, with_tags=0, labels_added=0, matched=len(matched), cloud_titles=len(titles))
    print(dict(stats), flush=True)
    for sid, item in matched.items():
        try:
            path = cloud.TRANSCRIPTS_DIR / (sid + ".json")
            if path.is_symlink():
                raise ValueError("Unexpected link")
            detail = {}
            fid = item["id"]
            try:
                detail = cloud.cloud_api("/file-app/v4/files/detail/" + quote(fid, safe=""))["data"]
                backfill(cloud.cloud_api, path, item, stats, detail)
            except Exception as exc:
                stats["content_" + type(exc).__name__] += 1
                detail = detail or {}
            labels = organization(raw[fid], detail, stats)
            import_labels(cloud, sid, path, labels, stats)
        except Exception as exc:
            stats[type(exc).__name__] += 1
    print(dict(stats))


if __name__ == "__main__":
    main()
