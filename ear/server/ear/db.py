"""SQLite ledger inside the encrypted Capture-Private volume.

The ledger is the source of truth for every chunk: received -> transcribed -> extracted,
plus where its audio is (inbox / quarantine / deleted). The phone's sha256 ledger is
reconciled against this to measure upload loss (Stage 2 acceptance).
"""
from __future__ import annotations
import json, sqlite3, time, uuid
from contextlib import contextmanager
from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
  id TEXT PRIMARY KEY,
  sha256 TEXT UNIQUE NOT NULL,
  device_id TEXT NOT NULL,
  source TEXT NOT NULL,              -- ambient | call | test
  start_ts TEXT, end_ts TEXT,
  start_epoch REAL, end_epoch REAL,
  counterparty TEXT, direction TEXT, sim TEXT,
  media_playing INTEGER DEFAULT 0,
  meta_json TEXT,
  orig_filename TEXT,
  bytes INTEGER,
  received_at REAL NOT NULL,
  priority INTEGER NOT NULL,         -- lower = sooner (call=0, ambient=5)
  status TEXT NOT NULL,              -- received|transcribing|transcribed|extracting|done|failed|gate_failed
  attempts INTEGER DEFAULT 0,
  last_error TEXT,
  audio_path TEXT,
  audio_state TEXT,                  -- inbox|quarantine|deleted
  delete_after REAL,
  transcript_path TEXT,
  extraction_path TEXT,
  note_path TEXT,
  audio_duration_s REAL,
  speech_duration_s REAL,
  language TEXT,
  model TEXT,
  gate_json TEXT,
  category TEXT,
  people_json TEXT,
  updated_at REAL
);
CREATE INDEX IF NOT EXISTS chunks_status ON chunks(status, priority, received_at);
CREATE INDEX IF NOT EXISTS chunks_start ON chunks(start_epoch);
CREATE TABLE IF NOT EXISTS devices (
  device_id TEXT PRIMARY KEY,
  token_sha256 TEXT NOT NULL,
  label TEXT,
  created_at REAL NOT NULL,
  revoked_at REAL
);
CREATE TABLE IF NOT EXISTS heartbeats (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  received_at REAL NOT NULL,
  phone_ts TEXT,
  state TEXT,                        -- capturing|silenced|paused|private|in_call|stopped
  queue_depth INTEGER, queue_bytes INTEGER,
  oldest_pending_epoch REAL,
  last_upload_epoch REAL,
  battery INTEGER, charging INTEGER,
  minutes_today REAL,
  app_version TEXT,
  last_error TEXT,
  extra_json TEXT
);
CREATE INDEX IF NOT EXISTS hb_dev ON heartbeats(device_id, received_at);
CREATE TABLE IF NOT EXISTS gaps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  start_ts TEXT, end_ts TEXT,
  start_epoch REAL, end_epoch REAL,
  reason TEXT NOT NULL,              -- private_mode|silenced|internet_call|in_call|service_dead|reboot
  detail TEXT,
  received_at REAL NOT NULL,
  UNIQUE(device_id, start_ts, reason)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  level TEXT NOT NULL,               -- info|warn|error|delete
  kind TEXT NOT NULL,
  chunk_id TEXT,
  message TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS alerts_sent (
  key TEXT PRIMARY KEY,
  last_ts REAL NOT NULL,
  active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS commitments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chunk_id TEXT NOT NULL,
  day TEXT NOT NULL,
  direction TEXT NOT NULL,           -- by_me | owed_to_me
  task TEXT NOT NULL,
  counterparty TEXT,
  deadline TEXT,
  confidence TEXT,
  source_quote TEXT,
  done INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS commit_day ON commitments(day);
CREATE VIRTUAL TABLE IF NOT EXISTS capture_fts USING fts5(
  chunk_id UNINDEXED, day UNINDEXED, source UNINDEXED, counterparty, category, summary, people, topics
);
"""


def db_path():
    return config.cp("db", "ear.db")


@contextmanager
def conn():
    c = sqlite3.connect(db_path(), timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=30000")
    try:
        yield c
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(devices)")}
        if "kind" not in cols:        # phone = always-on capture; desktop = records meetings only, may sleep
            c.execute("ALTER TABLE devices ADD COLUMN kind TEXT DEFAULT 'phone'")
        if "next_try" not in {r[1] for r in c.execute("PRAGMA table_info(chunks)")}:
            c.execute("ALTER TABLE chunks ADD COLUMN next_try REAL")   # retry back-off


def new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def event(level: str, kind: str, message: str, chunk_id: str | None = None):
    try:
        with conn() as c:
            c.execute("INSERT INTO events(ts,level,kind,chunk_id,message) VALUES (?,?,?,?,?)",
                      (time.time(), level, kind, chunk_id, message[:2000]))
    except Exception:
        pass  # DB may be unavailable (volume unmounted); alerts cover that path


def update_chunk(chunk_id: str, **fields):
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn() as c:
        c.execute(f"UPDATE chunks SET {cols} WHERE id=?", (*fields.values(), chunk_id))


def get_chunk(chunk_id: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM chunks WHERE id=?", (chunk_id,)).fetchone()
        return dict(r) if r else None


def dumps(o) -> str:
    return json.dumps(o, ensure_ascii=False)
