"""Read Plaud's legacy and migrated recording libraries through cloud_api."""

from urllib.parse import quote

MIGRATED = -1800907


def _check(reply):
    if not isinstance(reply, dict):
        raise ValueError("Invalid Plaud response")
    status = reply.get("status", 0)
    if status not in (0, "0"):
        code = str(status) if str(status).lstrip("-").isdigit() else "unknown"
        raise ValueError(f"Plaud Cloud request failed (status {code})")


def _data(reply):
    _check(reply)
    if not isinstance(reply.get("data"), dict):
        raise ValueError("Missing Plaud 4.0 data")
    return reply["data"]


def list_recordings(api, *, on_item=None):
    params = dict(skip=0, limit=9999, is_trash=0, sort_by="start_time", is_desc="true")
    reply = api("/file/simple/web", params=params)
    if not isinstance(reply, dict) or str(reply.get("status")) != str(MIGRATED):
        _check(reply)
        for key in ("data_file_list", "data_list"):
            if isinstance(reply.get(key), list) and reply[key]:
                return reply[key], False
        if any(reply.get(key) == [] for key in ("data_file_list", "data_list")):
            return [], False
        raise ValueError("Missing Plaud recording list")

    files = {}
    seen = set()
    params = dict(page_size=50, sort_by="created", sort_order="desc")
    while True:
        page = _data(api("/file-app/v4/recordings/all", params=params))
        if not isinstance(page.get("items"), list):
            raise ValueError("Missing Plaud 4.0 recording list")
        for item in page["items"]:
            fid = item.get("file_id")
            if not isinstance(fid, str) or not fid:
                raise ValueError("Missing Plaud 4.0 recording ID")
            if on_item is not None:
                on_item(fid, item)
            files[fid] = {
                "id": fid,
                "filename": item.get("name") or fid,
                "start_time": (item.get("created_at_show_ms") or 0) / 1000,
                "duration": (item.get("duration_ms") or 0) / 1000,
            }
        cursor = page.get("next_cursor")
        if not cursor:
            return list(files.values()), True
        if cursor in seen or len(seen) >= 399:
            raise ValueError("Plaud 4.0 pagination did not finish")
        seen.add(cursor)
        params = dict(params, cursor=cursor)


def audio_url(api, fid, migrated):
    if not migrated:
        reply = api(f"/file/temp-url/{fid}", params={"is_opus": 1})
        _check(reply)
        return reply.get("temp_url_opus") or reply.get("temp_url")
    detail = _data(api("/file-app/v4/files/detail/" + quote(fid, safe="")))
    for kind in ("AUDIO_TRANSCODED", "AUDIO"):
        for obj in detail.get("objects") or []:
            if obj.get("object_type") != kind:
                continue
            url = obj.get("content_url")
            cid = obj.get("content_id")
            if not url and cid:
                reply = api("/file-app/v4/files/content/url", method="POST", json_body={"content_ids": [cid]})
                url = (_data(reply).get("url_map") or {}).get(cid)
            if isinstance(url, str) and url.startswith("https://"):
                return url
    return None


def recording_key(fid):
    """Migrated legacy IDs gain an of_ prefix. Native f_ IDs keep theirs."""
    return str(fid).removeprefix("of_")


def merge_cloud_titles(config, titles):
    """Fill missing titles; follow remote renames only while the local title is unchanged."""
    names = config.setdefault("recording_names", {})
    previous = config.setdefault("plaud_imported_titles", {})
    deleted = set(config.get("deleted_ids", []))
    for sid, title in titles.items():
        if sid in deleted or not isinstance(title, str) or not title.strip():
            continue
        if sid in previous:
            if names.get(sid) != previous[sid]:
                continue
        elif names.get(sid):
            continue
        names[sid] = previous[sid] = title.strip()
