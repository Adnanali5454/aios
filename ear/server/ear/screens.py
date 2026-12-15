"""Screen memory (Rewind): what was on the user's screens, minute by minute.

The Mac app (laptop and home server Mac) captures the front display once a minute while the user is active, reads the text
ON THE MAC with Apple's Vision OCR, and sends: a small JPEG, the text, app, window title and web address.
  - Images live in Capture-Private/screens/ (encrypted volume) and are deleted after `screen.keep_image_days` (30).
    The text/timeline is kept (like transcripts).
  - Identical consecutive frames are merged (the earlier frame's end time is extended).
  - Excluded apps/sites never send an image or text (password managers, banking, private windows) — the Mac app
    filters, and the server re-checks.
Screen text is private like transcripts: never exposed to web-enabled agents; off in the MCP connector.
"""
from __future__ import annotations
import json, re, time
from datetime import datetime
from pathlib import Path
from . import config, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS screens (
  id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT, ts REAL, end_ts REAL, day TEXT, app TEXT, bundle TEXT,
  title TEXT, url TEXT, text TEXT, img_path TEXT, img_hash TEXT, private INTEGER DEFAULT 0, category TEXT, kind TEXT
);
CREATE INDEX IF NOT EXISTS screens_day ON screens(day, ts);
CREATE INDEX IF NOT EXISTS screens_dev_ts ON screens(device, ts);
CREATE VIRTUAL TABLE IF NOT EXISTS screen_fts USING fts5(screen_id UNINDEXED, day UNINDEXED, app, title, url, text);
"""

PRIVATE_RE = re.compile(r"(bank|netbanking|hdfc|icici|sbi\b|axis ?bank|kotak|paypal|razorpay|stripe\.com/.*(payout|balance)|"
                        r"1password|bitwarden|lastpass|keychain|passwords?\b|private browsing|incognito|\(private\))", re.I)


def init():
    with db.conn() as c:
        c.executescript(SCHEMA)


def _cfg() -> dict:
    return config.cfg().get("screen") or {}


def _dir(day: str) -> Path:
    y, m, d = day.split("-")
    p = config.cp("screens", y, m, d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def ingest(device: str, meta: dict, jpeg: bytes | None) -> dict:
    """One captured minute. Returns {"id": .., "merged": bool}."""
    init()
    ts = float(meta.get("ts") or time.time())
    end = float(meta.get("end_ts") or ts + 60)
    day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    app, title, url = (meta.get("app") or "")[:120], (meta.get("title") or "")[:300], (meta.get("url") or "")[:500]
    private = bool(meta.get("private")) or bool(PRIVATE_RE.search(f"{app} {title} {url}"))
    text = "" if private else (meta.get("text") or "")[:12000]
    h = meta.get("img_hash") or ""
    with db.conn() as c:
        last = c.execute("SELECT * FROM screens WHERE device=? ORDER BY ts DESC LIMIT 1", (device,)).fetchone()
        # same picture, same window, contiguous -> extend the previous frame instead of storing a duplicate
        if last and h and last["img_hash"] == h and last["app"] == app and last["title"] == title and ts - (last["end_ts"] or 0) < 180:
            c.execute("UPDATE screens SET end_ts=? WHERE id=?", (max(end, last["end_ts"] or 0), last["id"]))
            return {"id": last["id"], "merged": True}
    img_path = None
    if jpeg and not private:
        p = _dir(day) / f"{device}-{int(ts)}.jpg"
        p.write_bytes(jpeg)
        img_path = str(p)
    with db.conn() as c:
        sid = c.execute("INSERT INTO screens(device, ts, end_ts, day, app, bundle, title, url, text, img_path, img_hash, private) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (device, ts, end, day, app, (meta.get("bundle") or "")[:120], "(private)" if private else title,
                         "" if private else url, text, img_path, h, 1 if private else 0)).lastrowid
        if not private:
            c.execute("INSERT INTO screen_fts(screen_id, day, app, title, url, text) VALUES (?,?,?,?,?,?)",
                      (sid, day, app, title, url, text))
    return {"id": sid, "merged": False}


def purge_images():
    """Delete screenshots older than keep_image_days; the text and timeline stay."""
    days = int(_cfg().get("keep_image_days", 30))
    cutoff = time.time() - days * 86400
    n = 0
    with db.conn() as c:
        rows = c.execute("SELECT id, img_path FROM screens WHERE img_path IS NOT NULL AND ts < ?", (cutoff,)).fetchall()
        for r in rows:
            try:
                Path(r["img_path"]).unlink(missing_ok=True)
            except Exception:
                pass
            c.execute("UPDATE screens SET img_path=NULL WHERE id=?", (r["id"],))
            n += 1
    return n


def day_frames(day: str, device: str | None = None) -> list[dict]:
    init()
    q = "SELECT id, device, ts, end_ts, app, bundle, title, url, private, category, kind, img_path IS NOT NULL AS has_img, " \
        "substr(text, 1, 300) AS snippet FROM screens WHERE day=?"
    a = [day]
    if device:
        q += " AND device=?"; a.append(device)
    with db.conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY ts", a)]


def frame(sid: int) -> dict | None:
    with db.conn() as c:
        r = c.execute("SELECT * FROM screens WHERE id=?", (sid,)).fetchone()
    return dict(r) if r else None


def search(q: str, limit: int = 40, since_day: str | None = None) -> list[dict]:
    init()
    terms = " ".join(f'"{w}"' for w in re.findall(r"[\w@.\-]+", q)[:8])
    if not terms:
        return []
    sql = ("SELECT s.id, s.device, s.ts, s.day, s.app, s.title, s.url, snippet(screen_fts, 5, '[', ']', '…', 12) AS hit "
           "FROM screen_fts JOIN screens s ON s.id = screen_fts.screen_id WHERE screen_fts MATCH ?")
    args = [terms]
    if since_day:
        sql += " AND s.day >= ?"; args.append(since_day)
    with db.conn() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY s.ts DESC LIMIT ?", (*args, limit))]


def at(ts: float, device: str | None = None) -> dict | None:
    """What was on screen at a moment (used to understand audio: dictating to an AI, watching a series, a meeting)."""
    q = "SELECT * FROM screens WHERE ts <= ? AND end_ts >= ?"
    a = [ts + 30, ts - 30]
    if device:
        q += " AND device=?"; a.append(device)
    with db.conn() as c:
        r = c.execute(q + " ORDER BY ABS(ts - ?) LIMIT 1", (*a, ts)).fetchone()
    return dict(r) if r else None
