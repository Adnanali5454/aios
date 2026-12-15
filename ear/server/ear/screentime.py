"""iPhone lane for Rewind: Apple Screen Time data synced to a Mac ("Share Across Devices"), read from Biome.

iOS does not let any app record the screen or run always-on capture, but with Screen Time "Share Across Devices" on,
the iPhone's app-focus events sync into the Mac's ~/Library/Biome/streams/restricted/App.InFocus/remote/<device>/.
The AIOS Ear Mac app (with Full Disk Access) uploads those raw files + ~/Library/Biome/sync/sync.db; this module
parses them (vendored ccl_segb, MIT) and writes iPhone app spans into `activity` (device 'iphone').

Record payload (protobuf, per ActivityWatch/aw-import-screentime): field 3 = in_foreground (1 gained / 0 lost),
field 4 = CFAbsoluteTime (double), field 6 = bundle id. Apple's caveat: synced durations can be incomplete.
"""
from __future__ import annotations
import re, sqlite3, struct, time
from datetime import datetime
from pathlib import Path
from . import config, db
from .notes import TZ

CF_EPOCH = 978307200
NAMES = {  # friendly names for common iPhone apps (fallback: last bundle component)
    "com.burbn.instagram": "Instagram", "com.google.ios.youtube": "YouTube", "net.whatsapp.WhatsApp": "WhatsApp",
    "com.apple.mobilesafari": "Safari", "com.apple.MobileSMS": "Messages", "com.apple.mobilephone": "Phone",
    "com.netflix.Netflix": "Netflix", "in.startv.hotstar": "Hotstar", "com.amazon.aiv.AIVApp": "Prime Video",
    "com.google.chrome.ios": "Chrome", "com.linkedin.LinkedIn": "LinkedIn", "com.toyopagroup.picaboo": "Snapchat",
    "com.atebits.Tweetie2": "X", "ph.telegra.Telegraph": "Telegram", "com.spotify.client": "Spotify",
    "com.apple.mobilemail": "Mail", "com.google.Gmail": "Gmail", "com.facebook.Facebook": "Facebook",
    "com.apple.camera": "Camera", "com.apple.mobileslideshow": "Photos", "com.apple.Maps": "Maps",
    "com.openai.chat": "ChatGPT", "com.anthropic.claude": "Claude", "com.apple.springboard": None,
}


def _name(bundle: str) -> str | None:
    if bundle in NAMES:
        return NAMES[bundle]
    last = bundle.split(".")[-1]
    return re.sub(r"(?<!^)(?=[A-Z])", " ", last).strip() or bundle


def _varint(b: bytes, i: int) -> tuple[int, int]:
    v = s = 0
    while True:
        c = b[i]; i += 1
        v |= (c & 0x7F) << s
        if not c & 0x80:
            return v, i
        s += 7


def _decode(buf: bytes) -> dict:
    """Minimal protobuf reader: {field_number: value} for varint, 64-bit and length-delimited fields."""
    out, i = {}, 0
    try:
        while i < len(buf):
            key, i = _varint(buf, i)
            f, wt = key >> 3, key & 7
            if wt == 0:
                out[f], i = _varint(buf, i)
            elif wt == 1:
                out[f] = struct.unpack("<d", buf[i:i + 8])[0]; i += 8
            elif wt == 2:
                n, i = _varint(buf, i)
                out[f] = buf[i:i + n]; i += n
            elif wt == 5:
                out[f] = struct.unpack("<f", buf[i:i + 4])[0]; i += 4
            else:
                break
    except Exception:
        pass
    return out


def _root() -> Path:
    p = config.cp("screentime"); p.mkdir(exist_ok=True); return p


def store(uploader: str, rel: str, data: bytes) -> Path:
    rel = re.sub(r"[^A-Za-z0-9._/\-]", "_", rel).lstrip("/").replace("..", "_")
    p = _root() / uploader / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def ios_devices(uploader: str) -> set[str]:
    p = _root() / uploader / "sync.db"
    if not p.exists():
        return set()
    try:
        with sqlite3.connect(f"file:{p}?mode=ro", uri=True) as c:
            return {r[0] for r in c.execute("SELECT DISTINCT device_identifier FROM DevicePeer WHERE platform = 2")}
    except Exception:
        return set()


def _events(path: Path) -> list[tuple[float, str, bool]]:
    from .vendor import ccl_segb
    ev = []
    try:
        for rec in ccl_segb.read_segb_file(path):
            m = _decode(bytes(rec.data or b""))
            bundle = m.get(6)
            t = m.get(4)
            if not isinstance(bundle, (bytes, bytearray)) or not isinstance(t, float):
                continue
            ev.append((t + CF_EPOCH, bundle.decode("utf-8", "ignore"), bool(m.get(3, 0))))
    except Exception:
        return []
    return ev


def rebuild(uploader: str) -> int:
    """Parse every uploaded iOS stream file and (re)write iPhone spans. Idempotent."""
    ios = ios_devices(uploader)
    base = _root() / uploader / "App.InFocus" / "remote"
    if not base.exists():
        return 0
    events = []
    for dev_dir in base.iterdir():
        if not dev_dir.is_dir() or (ios and dev_dir.name not in ios):
            continue
        for f in dev_dir.rglob("*"):
            if f.is_file():
                events += _events(f)
    events.sort()
    spans, cur = [], None                                    # (bundle, start)
    for t, bundle, fg in events:
        if fg:
            if cur and cur[0] != bundle:
                spans.append((cur[0], cur[1], t))
            if not cur or cur[0] != bundle:
                cur = (bundle, t)
        elif cur and cur[0] == bundle:
            spans.append((cur[0], cur[1], t)); cur = None
    from . import activity
    activity._migrate()
    n = 0
    with db.conn() as c:
        if spans:
            c.execute("DELETE FROM activity WHERE device='iphone' AND start >= ?", (min(s[1] for s in spans) - 1,))
        for bundle, s, e in spans:
            name = _name(bundle)
            if not name or e - s < 5 or e - s > 6 * 3600:
                continue
            c.execute("INSERT INTO activity(device, app, title, start, end, day, kind, detail) VALUES (?,?,?,?,?,?,?,?)",
                      ("iphone", name, "", s, e, datetime.fromtimestamp(s, TZ).strftime("%Y-%m-%d"), "app", bundle))
            n += 1
    return n
