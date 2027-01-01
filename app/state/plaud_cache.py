"""Private offline cache for Plaud summary cards."""
import base64
import hashlib
import json
import re
import shutil
from urllib.parse import parse_qs

from app.state import plaud_cards
from app.state.cloud_metadata import summary_text
from app.utils.constants import DATA_DIR
from app.utils.fileio import atomic_write

CACHE = DATA_DIR / "plaud-card-cache"
LINK = re.compile(r"!?\[([^\]\n]*)\]\(plaud://(image|highlight-card|source)\?([^()\n]*)\)", re.I)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def folder(parent, name):
    child = parent / name
    if child.is_symlink():
        raise ValueError("Unexpected directory link")
    child.mkdir(mode=0o700, exist_ok=True)
    return child


def clear_cards(fid):
    if fid and not CACHE.is_symlink():
        shutil.rmtree(CACHE / digest(fid), ignore_errors=True)


def cached_card(api, fid, cid):
    if not fid or not re.fullmatch(r"c_[A-Za-z0-9_-]{1,160}", cid):
        return None
    directory = folder(folder(CACHE.parent, CACHE.name), digest(fid))
    path = directory / digest(cid)
    if path.is_file() and not path.is_symlink() and path.stat().st_size <= plaud_cards.MAX_BYTES:
        try:
            return plaud_cards.image_data([path.read_bytes()])
        except ValueError:
            pass
    if api is None:
        return None
    image = plaud_cards.get_card(api, fid, cid)
    if image:
        atomic_write(path, base64.b64decode(image.split(",", 1)[1]), mode=0o600)
    return image


def param(query, key):
    return parse_qs(query.replace("&amp;", "&")).get(key, [""])[0]


def cache_images(api, cfg, sid, data, stats):
    fid = cfg.get("cloud_file_ids", {}).get(sid)
    if not fid or sid in cfg.get("deleted_ids", []):
        return
    native = (data.get("plaud_native") or {}).get("summary")
    images = {}
    seen = set()
    for raw in (data.get("summary"), summary_text(json.dumps(native)) if native else ""):
        for m in LINK.finditer(raw or ""):
            if m[2].lower() != "image":
                continue
            cid = param(m[3], "id")
            if cid in seen:
                continue
            seen.add(cid)
            try:
                image = cached_card(api, fid, cid)
            except Exception:
                image = None
            if image:
                images[cid] = image
                stats["cards_ready"] += 1
            else:
                stats["cards_unavailable"] += 1
    return images
