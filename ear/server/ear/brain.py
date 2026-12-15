"""Long-term layer on top of conversations: people, facts about the user, goals, insights, semantic vectors, calendar,
Mac activity. All tables live in the encrypted Capture-Private ledger.
"""
from __future__ import annotations
import json, re, time
from datetime import date, datetime, timedelta
import numpy as np
from . import config, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE, aliases TEXT DEFAULT '[]',
  relation TEXT, notes TEXT, brief TEXT, brief_at REAL, created REAL NOT NULL, hidden INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS person_prints (
  id INTEGER PRIMARY KEY AUTOINCREMENT, person_id INTEGER NOT NULL, vec BLOB NOT NULL, source_chunk TEXT, label TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, category TEXT, status TEXT DEFAULT 'pending',
  confidence TEXT, source_conv TEXT, day TEXT, created REAL NOT NULL, updated REAL
);
CREATE INDEX IF NOT EXISTS facts_status ON facts(status);
CREATE TABLE IF NOT EXISTS goals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, horizon TEXT DEFAULT 'monthly', categories TEXT DEFAULT '[]',
  keywords TEXT DEFAULT '', target_date TEXT, status TEXT DEFAULT 'active', notes TEXT, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS insights (
  id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE, ts REAL NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
  body TEXT, refs TEXT DEFAULT '[]', read INTEGER DEFAULT 0, sent INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS insights_ts ON insights(ts);
CREATE TABLE IF NOT EXISTS vectors (
  kind TEXT NOT NULL, ref_id TEXT NOT NULL, day TEXT, text TEXT, vec BLOB NOT NULL, updated REAL,
  PRIMARY KEY (kind, ref_id)
);
CREATE TABLE IF NOT EXISTS calendar_events (
  id TEXT PRIMARY KEY, title TEXT, start REAL NOT NULL, end REAL, location TEXT, attendees TEXT DEFAULT '[]',
  source TEXT, updated REAL
);
CREATE INDEX IF NOT EXISTS cal_start ON calendar_events(start);
CREATE TABLE IF NOT EXISTS activity (
  id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT, app TEXT, title TEXT, start REAL NOT NULL, end REAL NOT NULL,
  day TEXT, category TEXT
);
CREATE INDEX IF NOT EXISTS act_day ON activity(day, start);
CREATE TABLE IF NOT EXISTS activity_cats (key TEXT PRIMARY KEY, category TEXT, updated REAL);
"""


def init():
    with db.conn() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(commitments)")}
        if "due_date" not in cols:
            c.execute("ALTER TABLE commitments ADD COLUMN due_date TEXT")      # resolved date; `deadline` keeps the words
        if "nudged" not in cols:
            c.execute("ALTER TABLE commitments ADD COLUMN nudged INTEGER DEFAULT 0")
    _vec_init()


def now_day() -> str:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(config.cfg()["watchdog"]["timezone"])).strftime("%Y-%m-%d")


# ------------------------------------------------------------------ deadlines -> dates
_DOW = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MON = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_HI = {"kal": "tomorrow", "aaj": "today", "parso": "day after tomorrow", "shaam": "evening", "raat": "tonight",
       "somvar": "monday", "mangalvar": "tuesday", "budhvar": "wednesday", "guruvar": "thursday", "shukravar": "friday",
       "shanivar": "saturday", "ravivar": "sunday", "agle hafte": "next week", "is hafte": "this week"}


_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
        "tenth": 10, "eleventh": 11, "twelfth": 12, "fifteenth": 15, "twentieth": 20, "thirtieth": 30}


def resolve_deadline(text: str | None, said_on: str) -> str | None:
    """'by Friday' said on 2026-09-23 -> '2026-09-25'. Returns None when the phrase has no clear date.
    The spoken words are always kept separately; this is only for reminders and sorting."""
    if not text:
        return None
    t = text.lower()
    t = re.sub(r"\bha(ph|f)t[ae]\b", "week", t)                        # Prime spells hafta/hafte as haphta/haphte
    t = re.sub(r"\b(ek|do|teen|char|paanch)\s+(week|din)\b", lambda m: f"in {dict(ek=1, do=2, teen=3, char=4, paanch=5)[m.group(1)]} "
               + ("weeks" if m.group(2) == "week" else "days"), t)
    for k, v in _HI.items():
        t = t.replace(k, v)
    t = t.replace("agle week", "next week").replace("is week", "this week")
    base = datetime.strptime(said_on, "%Y-%m-%d").date()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        return m.group(0)
    for w, n in _ORD.items():                                          # "July second" -> "July 2"
        t = re.sub(rf"\b{w}\b", str(n), t)
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s*(?:of\s+)?(" + "|".join(_MON) + r")[a-z]*", t) or \
        re.search(r"\b(" + "|".join(_MON) + r")[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?\b", t)
    if m:
        g = m.groups()
        d, mon = (int(g[0]), g[1]) if g[0].isdigit() else (int(g[1]), g[0])
        try:
            x = date(base.year, _MON.index(mon[:3]) + 1, d)
        except ValueError:
            return None
        if x < base - timedelta(days=30):
            nxt = x.replace(year=x.year + 1)
            # a date more than 30 days in the past is a mis-hearing, not next year (2026-09-29: "by July 2" said on
            # 24 Sep became 2027-07-02) -- unless it is a short year-end rollover ("15 January" said in November)
            return nxt.isoformat() if (nxt - base).days <= 120 else None
        return x.isoformat()
    if re.search(r"\b(" + "|".join(_MON) + r")[a-z]*\b", t):
        return None                                                        # a month with no day ("July weekend"): no date
    m = re.search(r"\b(\d{1,2})(st|nd|rd|th)\b", t)
    if m and 1 <= int(m.group(1)) <= 31:                                   # "30th": the next such day of the month
        d = int(m.group(1))
        y, mo = base.year, base.month
        if d < base.day:
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return None
    m = re.search(r"\b(?:before|by|till|until|upto|up to|tak)\s+(?:the\s+)?(\d{2})\b(?!\s*(?:am|pm|:|min|hour|hr|%|lakh|k\b|minutes|hours|students|people|sessions|calls))", t)
    if m and 13 <= int(m.group(1)) <= 31:                                  # "before 30" (no ordinal): a day of the month;
        d = int(m.group(1))                                                # 1-12 are left alone ("by 5" is usually a time)
        y, mo = base.year, base.month
        if d < base.day:
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return None
    if "day after tomorrow" in t:
        return (base + timedelta(days=2)).isoformat()
    if "tomorrow" in t:
        return (base + timedelta(days=1)).isoformat()
    if re.search(r"\b(today|tonight|this evening|evening|eod|end of (the )?day|abhi)\b", t):
        return base.isoformat()
    m = re.search(r"in (\d+|a|one|two|three|four|five) (day|days|week|weeks)", t)
    if m:
        n = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}.get(m.group(1)) or int(m.group(1))
        return (base + timedelta(days=n * (7 if "week" in m.group(2) else 1))).isoformat()
    if re.search(r"\b(a|one|1) week\b", t) and not re.search(r"\b(a|one|1) week (ago|back|pehle)\b", t):
        return (base + timedelta(days=7)).isoformat()                      # "give me a week"
    for i, dname in enumerate(_DOW):
        if re.search(rf"\b{dname}\b", t):
            ahead = (i - base.weekday()) % 7 or 7          # "next Monday" in everyday speech = the coming Monday
            return (base + timedelta(days=ahead)).isoformat()
    if "next week" in t:
        return (base + timedelta(days=7 - base.weekday())).isoformat()          # next Monday
    if re.search(r"end of (the )?week|this week|weekend", t):
        return (base + timedelta(days=(4 - base.weekday()) % 7)).isoformat()    # Friday
    if re.search(r"end of (the )?month|this month", t):
        nxt = (base.replace(day=28) + timedelta(days=4)).replace(day=1)
        return (nxt - timedelta(days=1)).isoformat()
    if "next month" in t:
        return (base.replace(day=28) + timedelta(days=4)).replace(day=1).isoformat()
    return None


def backfill_due_dates():
    init()
    with db.conn() as c:
        rows = c.execute("SELECT id, deadline, day FROM commitments WHERE deadline IS NOT NULL AND due_date IS NULL").fetchall()
        for r in rows:
            c.execute("UPDATE commitments SET due_date=? WHERE id=?", (resolve_deadline(r["deadline"], r["day"]), r["id"]))
    return len(rows)


# ------------------------------------------------------------------ vectors (local nomic-embed-text)
EMBED_INSTRUCT = "Instruct: Given a question about the user's life, retrieve the conversation passages, summaries or facts that answer it\nQuery: "


def embed_model() -> str:
    return config.cfg().get("embeddings", {}).get("model", "nomic-embed-text")


def embed(texts: list[str], kind: str = "document", model: str | None = None) -> np.ndarray:
    """Local Ollama embeddings. qwen3-embedding (multilingual: Hindi, Hinglish, English) takes an instruction on the query
    side only; nomic-embed-text (the old English-only model) takes search_query/search_document prefixes."""
    import urllib.request
    model = model or embed_model()
    if model.startswith("nomic"):
        texts = [("search_query: " if kind == "query" else "search_document: ") + t[:2000] for t in texts]
    else:
        texts = [(EMBED_INSTRUCT if kind == "query" else "") + t[:2000] for t in texts]
    req = urllib.request.Request(config.cfg()["llm"]["ollama"] + "/api/embed", data=json.dumps({"model": model, "input": texts}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        v = np.array(json.loads(r.read())["embeddings"], dtype=np.float32)
    return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)


def _vec_init():
    """vectors carry the model that made them (a model switch re-embeds in the background, never mixes spaces);
    vec_fts mirrors the same units for keyword (BM25) search."""
    with db.conn() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(vectors)")}
        if "model" not in cols:
            c.execute("ALTER TABLE vectors ADD COLUMN model TEXT")
            c.execute("UPDATE vectors SET model='nomic-embed-text'")
        c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS vec_fts USING fts5(kind UNINDEXED, ref_id UNINDEXED, day UNINDEXED, text)")
        if not c.execute("SELECT 1 FROM vec_fts LIMIT 1").fetchone():
            c.execute("INSERT INTO vec_fts(kind, ref_id, day, text) SELECT kind, ref_id, day, text FROM vectors")


def upsert_vectors(kind: str, items: list[tuple[str, str, str]]):
    """items: (ref_id, day, text)."""
    _vec_init()
    items = [i for i in items if i[2] and i[2].strip()]
    model = embed_model()
    for k in range(0, len(items), 32):
        batch = items[k:k + 32]
        vecs = embed([t for _, _, t in batch], model=model)
        with db.conn() as c:
            for (ref, day, text), v in zip(batch, vecs):
                c.execute("INSERT OR REPLACE INTO vectors(kind, ref_id, day, text, vec, updated, model) VALUES (?,?,?,?,?,?,?)",
                          (kind, ref, day, text[:4000], v.tobytes(), time.time(), model))
                c.execute("DELETE FROM vec_fts WHERE kind=? AND ref_id=?", (kind, ref))
                c.execute("INSERT INTO vec_fts(kind, ref_id, day, text) VALUES (?,?,?,?)", (kind, ref, day, text[:4000]))


def delete_vectors(kind: str, ref_like: str):
    with db.conn() as c:
        c.execute("DELETE FROM vectors WHERE kind=? AND ref_id LIKE ?", (kind, ref_like))
        c.execute("DELETE FROM vec_fts WHERE kind=? AND ref_id LIKE ?", (kind, ref_like))


def reembed(limit: int = 256) -> int:
    """Vectors made by an older embedding model -> re-embedded with the current one (background, idempotent)."""
    _vec_init()
    model = embed_model()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT kind, ref_id, day, text FROM vectors WHERE coalesce(model,'') != ? LIMIT ?",
                                           (model, limit))]
    by_kind: dict[str, list] = {}
    for r in rows:
        by_kind.setdefault(r["kind"], []).append((r["ref_id"], r["day"], r["text"]))
    for k, items in by_kind.items():
        upsert_vectors(k, items)
    return len(rows)


def prune_vectors() -> int:
    """Passages of conversations that no longer exist (regrouped, media taken out) leave the index."""
    _vec_init()
    with db.conn() as c:
        live = {r[0] for r in c.execute("SELECT id FROM conversations")}
        facts = {str(r[0]) for r in c.execute("SELECT id FROM facts WHERE status='confirmed' AND valid_to IS NULL")} \
            if "valid_to" in {r[1] for r in c.execute("PRAGMA table_info(facts)")} else None
        rows = c.execute("SELECT kind, ref_id FROM vectors").fetchall()
        dead = [(r["kind"], r["ref_id"]) for r in rows
                if (r["kind"] in ("conv", "seg", "chap") and re.split(r"[|#]", r["ref_id"])[0] not in live)
                or (r["kind"] == "fact" and facts is not None and r["ref_id"] not in facts)]
        for kind, ref in dead:
            c.execute("DELETE FROM vectors WHERE kind=? AND ref_id=?", (kind, ref))
            c.execute("DELETE FROM vec_fts WHERE kind=? AND ref_id=?", (kind, ref))
    return len(dead)


def _fts_q(q: str) -> str | None:
    words = [w for w in re.findall(r"[\w']+", q.lower()) if len(w) > 2 and w not in
             {"the", "and", "what", "did", "who", "when", "how", "was", "were", "about", "with", "for", "that", "this", "have",
              "has", "said", "say", "tell", "does", "from", "any", "all", "last", "week", "today", "yesterday"}]
    return " OR ".join(f'"{w}"' for w in words[:12]) or None


def semantic_search(query: str, kinds: tuple[str, ...] = ("conv", "seg", "fact"), start: str | None = None,
                    end: str | None = None, k: int = 12) -> list[dict]:
    """Hybrid search: meaning (multilingual vectors) + exact words (BM25 over the same passages), fused by rank
    (reciprocal rank fusion) — names, numbers and rare terms are found even when the vectors miss them."""
    _vec_init()
    model = embed_model()
    where, args = [f"kind IN ({','.join('?' * len(kinds))})"], list(kinds)
    if start:
        where.append("(day IS NULL OR day >= ?)"); args.append(start)
    if end:
        where.append("(day IS NULL OR day <= ?)"); args.append(end)
    with db.conn() as c:
        rows = c.execute(f"SELECT kind, ref_id, day, text, vec FROM vectors WHERE {' AND '.join(where)} AND model=?",
                         (*args, model)).fetchall()
        fq = _fts_q(query)
        lex = []
        if fq:
            try:
                lex = c.execute(f"SELECT kind, ref_id, day, text FROM vec_fts WHERE vec_fts MATCH ? AND {' AND '.join(where)} "
                                f"ORDER BY rank LIMIT 60", (fq, *args)).fetchall()
            except Exception:
                lex = []
    fused: dict[tuple, dict] = {}
    if rows:
        q = embed([query], "query", model=model)[0]
        m = np.frombuffer(b"".join(r["vec"] for r in rows), dtype=np.float32).reshape(len(rows), -1)
        sims = m @ q
        for rank, i in enumerate(np.argsort(-sims)[:60]):
            r = rows[i]
            fused[(r["kind"], r["ref_id"])] = {"kind": r["kind"], "ref_id": r["ref_id"], "day": r["day"], "text": r["text"],
                                               "sim": round(float(sims[i]), 3), "rrf": 1 / (60 + rank)}
    for rank, r in enumerate(lex):
        key = (r["kind"], r["ref_id"])
        hit = fused.setdefault(key, {"kind": r["kind"], "ref_id": r["ref_id"], "day": r["day"], "text": r["text"], "sim": None, "rrf": 0.0})
        hit["rrf"] += 1 / (60 + rank)
        hit["keyword"] = True
    out, seen = [], set()
    for h in sorted(fused.values(), key=lambda h: -h["rrf"]):
        key = re.sub(r"\W+", " ", (h["text"] or "").lower()).strip()[:300]
        if key in seen:
            continue                                       # the same passage stored under an old conversation id
        seen.add(key); out.append(h)
        if len(out) >= k:
            break
    for h in out:
        h["score"] = round(h.pop("rrf") * 60, 3)            # ~1.0 = top of one list, ~2.0 = top of both
    return out


def index_conversation(conv: dict):
    """Conversation summary + transcript windows (~700 chars) -> vectors."""
    from pathlib import Path
    items = []
    if conv.get("summary") or conv.get("title"):
        who = f" with {conv['counterparty']}" if conv.get("counterparty") else ""
        items.append((conv["id"], conv["day"], f"{conv.get('title') or ''}{who}. {conv.get('summary') or ''}"))
    upsert_vectors("conv", items)
    segs_items = []
    for cid in json.loads(conv.get("chunk_ids") or "[]"):
        ch = db.get_chunk(cid)
        if not ch or not ch.get("transcript_path"):
            continue
        try:
            doc = json.loads(Path(ch["transcript_path"]).read_text(encoding="utf-8"))
        except Exception:
            continue
        buf, n = "", 0
        for s in doc.get("segments", []):
            buf += f"{s.get('speaker') or 'Speaker'}: {s['text']}\n"
            if len(buf) > 700:
                segs_items.append((f"{conv['id']}|{cid}#{n}", conv["day"], buf)); buf, n = "", n + 1
        if buf.strip():
            segs_items.append((f"{conv['id']}|{cid}#{n}", conv["day"], buf))
    delete_vectors("seg", conv["id"] + "|%")
    upsert_vectors("seg", segs_items)


# ------------------------------------------------------------------ insights inbox
def add_insight(key: str, kind: str, title: str, body: str, refs: list | None = None) -> bool:
    """Insert once per key. Returns True if new."""
    with db.conn() as c:
        cur = c.execute("INSERT OR IGNORE INTO insights(key, ts, kind, title, body, refs) VALUES (?,?,?,?,?,?)",
                        (key, time.time(), kind, title, body, json.dumps(refs or [])))
        return cur.rowcount > 0
