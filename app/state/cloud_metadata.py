"""Shared metadata import for Plaud 4 downloads and the standalone backfill."""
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


def decode_body(raw):
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Markdown may start with a link, image or quoted paragraph.
        return raw.strip()


def summary_text(raw):
    def extract(value, depth=0):
        if depth > 10:
            return ""
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, list):
            return "\n\n".join(filter(None, (extract(x, depth + 1) for x in value)))
        if isinstance(value, dict):
            for key in ("ai_content", "summary", "markdown", "content", "text", "data", "blocks", "sections"):
                result = extract(value.get(key), depth + 1)
                if result:
                    return result
        return ""

    return extract(decode_body(raw))


def clean_native(value):
    """Keep content, never signed delivery links or attachment URLs."""
    if isinstance(value, list):
        return [clean_native(v) for v in value]
    if isinstance(value, dict):
        return {k: clean_native(v) for k, v in value.items()
                if not k.lower().endswith(("url", "_link", "url_map", "token"))}
    if isinstance(value, str) and ("X-Amz-Signature=" in value or "X-Goog-Signature=" in value):
        return "[attachment]"
    return value


def fetch_native(api, detail, data, stats):
    native = dict(data.get("plaud_native") or {})
    versions = dict(data.get("plaud_versions") or {})
    keywords = (detail.get("meta") or {}).get("keywords")
    if keywords is not None:
        native["keywords"] = clean_native(keywords)
    for kind in ("TRANSCRIPT", "SUMMARY", "POLISHED_TRANSCRIPT", "OUTLINE", "MARK_MEMO"):
        key = kind.lower()
        candidates = [o for o in detail.get("objects") or [] if o.get("object_type") == kind
                      and (str(o.get("task_status")) == "1"
                           or (kind == "MARK_MEMO" and o.get("task_status") is None))]
        if kind == "SUMMARY":
            candidates.sort(key=lambda o: not str(o.get("content_id")).startswith("auto_sum:"))
        for obj in candidates:
            version = [obj.get(k) for k in ("content_id", "version_ms", "updated_at")]
            if native.get(key) and versions.get(key) == version:
                break
            try:
                raw = payload(api, obj)
                value = clean_native(decode_body(raw))
                if not value:
                    stats[key + "_empty"] += 1
                    continue
                native[key] = value
                versions[key] = version
                break
            except Exception as exc:
                stats[key + "_" + type(exc).__name__] += 1
        if native.get(key):
            stats["stored_" + key] += 1
    if native.get("keywords"):
        stats["stored_keywords"] += 1
    return native, versions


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
    history = config.setdefault("plaud_imported_labels", {}).setdefault(sid, [])
    for raw in old + labels:
        if raw in history and raw not in old:
            continue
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
            history.append(raw)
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

    snapshot = cloud.load_config()
    history = snapshot.get("plaud_imported_labels", {}).get(sid, [])
    if all(t in history for t in labels) and old == snapshot.get("recording_tags", {}).get(sid, []):
        return
    if sid in snapshot.get("deleted_ids", []):
        return
    cloud.update_config(apply)
    if path.exists() and merged != old and set(old).issubset(merged):
        data["tags"] = merged
        atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))
    elif not set(old).issubset(merged):
        stats["mirror_skipped"] += 1


def backfill(api, path, item, stats, detail=None, guard=None):
    from app.utils.fileio import atomic_write

    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    wants_text = not (data.get("text") or data.get("segments"))
    if detail is None:
        detail = api("/file-app/v4/files/detail/" + quote(item["id"], safe=""))["data"]
    native, versions = fetch_native(api, detail, data, stats)
    additions = {}
    if wants_text:
        for key in ("transcript", "polished_transcript"):
            if native.get(key):
                parsed = parse_text(json.dumps(native[key]), item.get("duration", 0))
                if parsed:
                    additions.update(parsed)
                    break
    if native.get("summary") and not data.get("summary"):
        summary = summary_text(json.dumps(native["summary"]))
        if summary:
            additions["summary"] = summary
        else:
            stats["summary_unknown_format"] += 1
    if not (data.get("text") or data.get("segments") or additions.get("text")):
        stats["missing_transcript"] += 1
        return
    changed = native != data.get("plaud_native", {}) or versions != data.get("plaud_versions", {})
    if additions or changed:
        from app.utils.transcript_locks import get_transcript_lock

        with get_transcript_lock(path.stem):
            if path.is_symlink() or (guard and not guard()):
                return
            latest = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if latest != data:
                stats["concurrent_edit"] += 1
                return
            for key, value in additions.items():
                if not data.get(key):
                    data[key] = value
            if changed:
                data.update(plaud_native=native, plaud_versions=versions)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))
            stats["native_updated"] += int(changed)
            stats["transcripts_added"] += int("text" in additions)
            stats["summaries_added"] += int("summary" in additions)


def sync_metadata(cloud, matched, raw):
    from app.state.cloud_files import merge_cloud_titles
    from app.utils.paths import validate_session_id
    from app.utils.transcript_locks import get_transcript_lock

    titles = {sid: f["filename"] for sid, f in matched.items() if f["filename"] != f["id"]}
    stats = Counter(with_folder=0, with_tags=0, labels_added=0, matched=len(matched), cloud_titles=len(titles))
    names = cloud.load_config().get("recording_names", {})
    if any(names.get(s) != title for s, title in titles.items()):
        def update(c):
            before = dict(c.get("recording_names", {}))
            merge_cloud_titles(c, titles)
            stats["titles_updated"] = sum(before.get(s) != c["recording_names"].get(s) for s in titles)

        cloud.update_config(update)
    for sid, item in matched.items():
        try:
            validate_session_id(sid)
            path = cloud.TRANSCRIPTS_DIR / (sid + ".json")
            fid = item["id"]

            def active():
                return sid not in cloud.load_config().get("deleted_ids", [])

            if path.is_symlink() or not active():
                continue
            detail = {}
            try:
                reply = cloud.cloud_api("/file-app/v4/files/detail/" + quote(fid, safe=""))
                if not isinstance(reply.get("data"), dict):
                    raise ValueError("Invalid metadata response")
                detail = reply["data"]
                backfill(cloud.cloud_api, path, item, stats, detail, active)
            except Exception as exc:
                stats["content_" + type(exc).__name__] += 1
            labels = organization(raw[fid], detail, stats)
            with get_transcript_lock(sid):
                if not path.is_symlink() and active():
                    import_labels(cloud, sid, path, labels, stats)
            if path.is_file() and not path.is_symlink() and active():
                from app.state.plaud_cache import cache_images

                cache_images(cloud.cloud_api, cloud.load_config(), sid, json.loads(path.read_text(encoding="utf-8")), stats)
        except Exception as exc:
            stats[type(exc).__name__] += 1
    return dict(stats)
