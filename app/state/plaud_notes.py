"""Local card cache and opt-in Markdown mirror for a shared Obsidian/LifeOS folder."""
import base64
import hashlib
import json
import re
import shutil
import threading
from pathlib import Path
from urllib.parse import parse_qs

from app.state import plaud_cards
from app.state.cloud_metadata import parse_text, summary_text
from app.utils.constants import DATA_DIR
from app.utils.fileio import atomic_write

CACHE = DATA_DIR / "plaud-card-cache"
STATE = DATA_DIR / "plaud-note-state"
LOCK = threading.RLock()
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


def stamp(seconds):
    whole = max(0, int(seconds))
    return f"{whole // 3600:02}:{whole // 60 % 60:02}:{whole % 60:02}"


def param(query, key):
    return parse_qs(query.replace("&amp;", "&")).get(key, [""])[0]


def readable(value):
    if isinstance(value, list):
        return "\n".join(filter(None, (readable(v) for v in value)))
    if isinstance(value, dict):
        ms = next((value[k] for k in ("timestamp", "start_time", "startTime", "start_ms", "start")
                   if isinstance(value.get(k), (int, float))), None)
        prefix = f"[{stamp(ms / 1000)}] " if ms is not None else ""
        parts = [readable(value[k]) for k in ("title", "heading", "name", "topic", "text", "content",
                 "summary", "memo", "mark_type", "keyword", "children", "items", "chapters", "outline",
                 "data", "segments", "paragraphs", "keywords") if k in value]
        return prefix + " ".join(filter(None, parts))
    return str(value) if value is not None else ""


def transcript(data, names):
    lines = []
    for seg in data.get("segments") or []:
        label = seg.get("speaker", "")
        speaker = names.get(label) or label
        time = stamp(seg.get("start") or 0)
        lines.append(f"[{time}] " + (f"**{speaker}** " if speaker else "") + seg.get("text", ""))
    return "\n\n".join(lines) or data.get("text", "")


def markdown(title, tags, data, cards):
    native = data.get("plaud_native") or {}
    names = data.get("speaker_names") or {}
    lines = ["---", "source: OpenPin", "title: " + json.dumps(title, ensure_ascii=False),
             "plaud_tags: " + json.dumps(tags, ensure_ascii=False), "---", "", "# " + title]
    embedded = set()

    def replace(m):
        label, kind, query = m.groups()
        if kind.lower() == "image":
            cid = param(query, "id")
            if cid in cards and cid not in embedded:
                embedded.add(cid)
                return f"\n\n![Plaud]({cards[cid]})\n\n"
            return label
        if kind.lower() == "source":
            ms = param(query, "start_time")
            return f"[{stamp(int(ms) / 1000)}]" if re.fullmatch("[0-9]{1,15}", ms) else label
        return " · ".join(filter(None, (param(query, "title"), param(query, "detail"))))

    def section(heading, value):
        if value:
            lines.extend(["", "## " + heading, "", LINK.sub(replace, value)])

    def clean_summary(value):
        return summary_text(json.dumps(value)) if value else ""

    summary = data.get("summary", "")
    original = clean_summary(native.get("summary"))
    section("Summary", summary or original)
    if summary and original and original != summary:
        section("Plaud summary", original)
    for key in ("keywords", "outline", "mark_memo"):
        section(key.replace("_", " ").title(), readable(native.get(key)))
    local = transcript(data, names)
    section("Transcript", local)
    for key, heading in (("transcript", "Plaud original"), ("polished_transcript", "Plaud polished")):
        raw = native.get(key)
        if raw:
            parsed = parse_text(json.dumps(raw), data.get("duration") or 0)
            text = transcript(parsed, names) or readable(raw)
            if text != local:
                section(heading, text)
    return "\n".join(lines).strip() + "\n"


def export_note(root, fid, title, tags, data, images):
    root = Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Select an existing vault")
    with LOCK:
        dest = folder(root, "OpenPin")
        state = folder(STATE.parent, STATE.name) / digest(str(dest.resolve()) + "/" + fid)
        previous = json.loads(state.read_text()) if state.is_file() and not state.is_symlink() else {}
        slug = re.sub(r"[^\w .-]", "-", title)[:48].strip(" .") or "Meeting"
        name = previous.get("file") or f"{slug} - {digest(fid)[:12]}.md"
        if Path(name).name != name or not name.endswith(".md"):
            raise ValueError("Invalid note name")
        note = dest / name
        if note.is_symlink():
            raise ValueError("Unexpected note link")
        current = note.read_text(encoding="utf-8") if note.exists() else None
        if current is not None and digest(current) != previous.get("hash"):
            return "edited"
        cards = {}
        for cid, image in images.items():
            header, content = image.split(",", 1)
            ext = header.split("/")[1].split(";")[0]
            filename = digest(fid + "/" + cid)[:32] + "." + ext
            asset = folder(dest, "assets") / filename
            if asset.is_symlink():
                raise ValueError("Unexpected image link")
            if not asset.exists():
                atomic_write(asset, base64.b64decode(content))
            cards[cid] = "assets/" + filename
        body = markdown(title, tags, data, cards)
        if current == body:
            return "unchanged"
        atomic_write(note, body)
        atomic_write(state, json.dumps({"file": name, "hash": digest(body)}))
        return "saved"


def sync_note(api, cfg, sid, data, stats, root=None):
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
    root = root or cfg.get("plaud_notes_vault")
    if root:
        title = cfg.get("recording_names", {}).get(sid) or data.get("auto_title") or sid
        outcome = export_note(root, fid, title, cfg.get("recording_tags", {}).get(sid, []), data, images)
        stats["notes_" + outcome] += 1
