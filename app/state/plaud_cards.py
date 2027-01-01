"""Resolve a recording's own Plaud summary image without exposing signed links."""

import base64
import re
from urllib.parse import quote, urlsplit

MAX_BYTES = 8 * 1024 * 1024


def card_url(api, fid, cid):
    if not fid or not re.fullmatch(r"c_[A-Za-z0-9_-]{1,160}", cid):
        return None
    detail = api("/file-app/v4/files/detail/" + quote(fid, safe="")).get("data") or {}
    url = (detail.get("relation_content_mapping") or {}).get(cid)
    if not url:
        related = any(
            o.get("object_type") == "SUMMARY" and cid in (o.get("relation_content_ids") or [])
            for o in detail.get("objects") or []
            if isinstance(o.get("relation_content_ids"), list)
        )
        if not related:
            return None
        response = api("/file-app/v4/files/content/url", method="POST", json_body={"content_ids": [cid]})
        url = ((response.get("data") or {}).get("url_map") or {}).get(cid)
    if isinstance(url, str):
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
            return url
    return None


def image_data(chunks):
    buf = bytearray()
    for chunk in chunks:
        if len(buf) + len(chunk) > MAX_BYTES:
            raise ValueError("Image too large")
        buf.extend(chunk)
    if buf.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt = "png"
    elif buf.startswith(b"\xff\xd8\xff"):
        fmt = "jpeg"
    elif buf.startswith(b"RIFF") and buf[8:12] == b"WEBP":
        fmt = "webp"
    elif buf.startswith((b"GIF87a", b"GIF89a")):
        fmt = "gif"
    else:
        raise ValueError("Unsupported image")
    return "data:image/" + fmt + ";base64," + base64.b64encode(buf).decode("ascii")


def get_card(api, fid, cid):
    import requests

    url = card_url(api, fid, cid)
    if not url:
        return None
    with requests.get(url, stream=True, timeout=(5, 15), allow_redirects=False) as response:
        if response.status_code != 200:
            return None
        return image_data(response.iter_content(65536))
