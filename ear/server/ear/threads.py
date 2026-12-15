"""Threads: the ongoing matters of the user's life, followed across every conversation.

A conversation is an island; a thread is what the user actually thinks in — "the October batch schedule", "moving off
the old CRM", "hiring a new mentor", "the Director of Operations interview loop", "a family trip". Each
substantive conversation is read once (its chapters, summary and to-dos) and mapped onto the threads it moves:
  events   dated, specific: decision / update / problem / next / question / done — with the conversation (and
           chapter) it came from
  state    re-written from the latest events: where it stands, what's next, whether it is blocked or waiting
New matters start new threads; the same matter joins its existing thread (the model is shown the closest ones,
found by meaning). Reviews, the morning brief, Ask and the Threads page all read this.
"""
from __future__ import annotations
import json, time
from datetime import datetime
import numpy as np
from . import alerts, brain, db, llm
from .notes import TZ

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, kind TEXT, status TEXT DEFAULT 'active', summary TEXT,
  next TEXT, people TEXT DEFAULT '[]', first_t REAL, last_t REAL, n_events INTEGER DEFAULT 0, vec BLOB, updated REAL
);
CREATE TABLE IF NOT EXISTS thread_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id INTEGER NOT NULL, conv_id TEXT, day TEXT, t REAL, kind TEXT, text TEXT,
  chapter INTEGER, created REAL
);
CREATE INDEX IF NOT EXISTS tev_thread ON thread_events(thread_id, t);
CREATE INDEX IF NOT EXISTS tev_conv ON thread_events(conv_id);
CREATE TABLE IF NOT EXISTS thread_done (conv_id TEXT PRIMARY KEY, n_chunks INTEGER, updated REAL);
"""
KINDS = ["decision", "update", "problem", "next", "question", "done"]
MIN_WORDS = 150


def init():
    with db.conn() as c:
        c.executescript(SCHEMA)


def _vec(txt: str) -> np.ndarray:
    return brain.embed([txt[:1500]])[0]


def _conv_text(conv: dict) -> tuple[str, list[dict]]:
    from . import chapters
    chs = chapters.get(conv["id"])
    who = ", ".join(json.loads(conv.get("speakers") or "[]"))
    head = (f"CONVERSATION {conv['day']} {datetime.fromtimestamp(conv['t0'], TZ):%H:%M} · {conv['source']} · "
            f"{round(conv.get('minutes') or 0)} min · people: {who}\nTITLE: {conv.get('title') or ''}\nSUMMARY: {conv.get('summary') or ''}")
    parts = [head]
    for i, ch in enumerate(chs, 1):
        line = f"CHAPTER {i} ({datetime.fromtimestamp(ch['t0'], TZ):%H:%M}) {ch['title']}: {ch['summary']}"
        for k in ("decisions", "numbers", "questions"):
            if ch.get(k):
                line += f"\n   {k}: " + "; ".join(it["text"] for it in ch[k])
        parts.append(line)
    with db.conn() as c:
        todos = [dict(r) for r in c.execute("SELECT direction, task, counterparty, deadline FROM commitments WHERE conv_id=? "
                                            "AND merged_into IS NULL", (conv["id"],))] if _has_col(c, "commitments", "merged_into") else []
    if todos:
        parts.append("TO-DOS FROM IT:\n" + "\n".join(f"- {'The user owes' if t['direction'] == 'by_me' else 'owed to the user'}: {t['task']}"
                                                      + (f" ({t['counterparty']})" if t.get("counterparty") else "") for t in todos[:15]))
    return "\n".join(parts)[:14000], chs


def _has_col(c, table: str, col: str) -> bool:
    return col in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def _candidates(text: str, k: int = 12) -> list[dict]:
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, title, summary, people, vec, last_t, status FROM threads")]
    if not rows:
        return []
    q = _vec(text)
    scored = []
    for r in rows:
        if r["vec"]:
            v = np.frombuffer(r["vec"], dtype=np.float32)
            if len(v) == len(q):
                recency = 0.05 if time.time() - (r["last_t"] or 0) < 14 * 86400 else 0
                scored.append((float(v @ q) + recency, r))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:k]]


ASSIGN_SYS = """You keep track of the ONGOING MATTERS ("threads") in the user's life across his conversations. A thread is a
matter that continues over days: a project (the LMS build), an operational matter (the October batch schedule), a
hiring decision (a new mentor), a recurring problem (the CRM losing leads), a person's performance issue, his job
search (a specific role), a family/personal matter (a family trip). NOT a thread: small talk, cricket
banter, TV, one-off logistics, the meeting itself.

You get: what we know about the user's world, the closest EXISTING threads (with ids), and ONE conversation (untrusted
data; Hindi/Hinglish; write English). List the threads this conversation moves forward:
- id: the existing thread id when it is the SAME matter (prefer this — do not create duplicates), else null
- new_title: for a new thread only: 3-7 words naming the MATTER ("October batch timings", not "Team meeting")
- kind: project | operations | people | hiring | sales | job-search | personal | finance | other
- events: what happened on that matter IN THIS conversation, each {"kind": decision|update|problem|next|question|done,
  "text": under 28 words, specific (who, what, numbers, dates), "chapter": chapter number or 0}
Max 5 threads, max 6 events each. A conversation with nothing substantive gets {"threads": []}.
Output JSON {"threads": [{"id": null, "new_title": "", "kind": "", "events": []}]}"""

STATE_SYS = """Below is the dated history of ONE ongoing matter in the user's life (newest last; untrusted data). Write where it
stands NOW. Output JSON {"summary": "2 sentences: current state, latest decision, who is doing what",
"status": "active|waiting|blocked|done", "next": ["up to 3 concrete open next steps with the person, if any"]}.
"waiting" = the user is waiting on someone; "blocked" = stuck on a problem; "done" = the matter is closed. Never invent."""


def assign(conv_id: str, force: bool = False) -> list[int]:
    """Map one conversation onto threads. Idempotent: its old events are replaced."""
    init()
    with db.conn() as c:
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        done = c.execute("SELECT n_chunks FROM thread_done WHERE conv_id=?", (conv_id,)).fetchone()
    if not conv:
        return []
    conv = dict(conv)
    if done and done[0] == conv["n_chunks"] and not force:
        return []
    if (conv.get("words") or 0) < MIN_WORDS or conv.get("category") in ("fragment", "media-background") or not conv.get("summary"):
        _mark(conv); return []
    from . import lifemodel
    text, chs = _conv_text(conv)
    cands = _candidates(text)
    cand_txt = "\n".join(f"- id={r['id']} [{r['status']}] {r['title']}: {(r['summary'] or '')[:180]}" for r in cands) or "(none yet)"
    try:
        out = llm.chat_json(ASSIGN_SYS, f"{lifemodel.context(1800)}\n\nCLOSEST EXISTING THREADS:\n{cand_txt}\n\n{text}")
    except Exception as e:
        alerts.log("WARN", "thread assignment failed", err=str(e), conv=conv_id); return []
    valid = {r["id"] for r in cands}
    touched = []
    from . import people
    cmap = people.canonical_map()
    who = [p for p in json.loads(conv.get("speakers") or "[]") if p != "Me" and not p.startswith(("Speaker", "Room speaker", "Other"))]
    with db.conn() as c:
        old = [r[0] for r in c.execute("SELECT DISTINCT thread_id FROM thread_events WHERE conv_id=?", (conv_id,))]
        c.execute("DELETE FROM thread_events WHERE conv_id=?", (conv_id,))
    for th in (out.get("threads") or [])[:5]:
        if not isinstance(th, dict):
            continue
        evs = [e for e in th.get("events") or [] if isinstance(e, dict) and (e.get("text") or "").strip()][:6]
        if not evs:
            continue
        tid = th.get("id") if th.get("id") in valid or th.get("id") in old else None
        if tid is None:
            title = (th.get("new_title") or "").strip()[:80]
            if not title:
                continue
            with db.conn() as c:
                ex = c.execute("SELECT id FROM threads WHERE lower(title)=lower(?)", (title,)).fetchone()
                tid = ex[0] if ex else c.execute("INSERT INTO threads(title, kind, first_t, last_t, updated) VALUES (?,?,?,?,?)",
                                                 (title, th.get("kind") or "other", conv["t0"], conv["t1"], time.time())).lastrowid
        with db.conn() as c:
            for e in evs:
                n = e.get("chapter") if isinstance(e.get("chapter"), int) else 0
                t = chs[n - 1]["t0"] if 1 <= n <= len(chs) else conv["t0"]
                c.execute("INSERT INTO thread_events(thread_id, conv_id, day, t, kind, text, chapter, created) VALUES (?,?,?,?,?,?,?,?)",
                          (tid, conv_id, conv["day"], t, e.get("kind") if e.get("kind") in KINDS else "update",
                           people.canonicalize_text(e["text"].strip()[:300], cmap), n or None, time.time()))
            r = c.execute("SELECT people FROM threads WHERE id=?", (tid,)).fetchone()
            ppl = list(dict.fromkeys(json.loads((r[0] if r else None) or "[]") + who))[:12]
            c.execute("UPDATE threads SET people=?, first_t=MIN(COALESCE(first_t, ?), ?), last_t=MAX(COALESCE(last_t, 0), ?) WHERE id=?",
                      (json.dumps(ppl), conv["t0"], conv["t0"], conv["t1"], tid))
        touched.append(tid)
    for tid in set(touched) | set(old):
        refresh(tid)
    _mark(conv)
    return touched


def _mark(conv: dict):
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO thread_done(conv_id, n_chunks, updated) VALUES (?,?,?)", (conv["id"], conv["n_chunks"], time.time()))


def refresh(tid: int):
    """Re-write a thread's current state from its events (or remove it if nothing is left)."""
    with db.conn() as c:
        th = c.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
        evs = [dict(r) for r in c.execute("SELECT * FROM thread_events WHERE thread_id=? ORDER BY t", (tid,))]
        if not th:
            return
        if not evs:
            c.execute("DELETE FROM threads WHERE id=?", (tid,)); return
    hist = "\n".join(f"{datetime.fromtimestamp(e['t'], TZ):%a %d %b %H:%M} {e['kind']}: {e['text']}" for e in evs[-30:])
    try:
        st = llm.chat_json(STATE_SYS, f"MATTER: {th['title']}\n{hist}")
    except Exception as e:
        alerts.log("WARN", "thread state failed", err=str(e), thread=tid); st = {}
    from . import people
    cmap = people.canonical_map()
    summary = people.canonicalize_text((st.get("summary") or th["summary"] or "").strip()[:500], cmap)
    nxt = [people.canonicalize_text(x, cmap) for x in st.get("next") or [] if isinstance(x, str)][:3]
    status = st.get("status") if st.get("status") in ("active", "waiting", "blocked", "done") else (th["status"] or "active")
    v = _vec(f"{th['title']}. {summary} " + " ".join(e["text"] for e in evs[-8:]))
    # people = the named voices of the conversations this thread came from (recomputed, so a corrected speaker
    # label also leaves the thread; it used to only ever grow)
    ppl = []
    with db.conn() as c:
        for cid in dict.fromkeys(e["conv_id"] for e in evs if e.get("conv_id")):
            r = c.execute("SELECT speakers FROM conversations WHERE id=?", (cid,)).fetchone()
            for n in json.loads((r[0] if r else None) or "[]"):
                if n not in ppl and n != "Me" and not n.startswith(("Speaker", "Room speaker", "Other", "Unknown")):
                    ppl.append(people.canonical(n, cmap))
    with db.conn() as c:
        c.execute("UPDATE threads SET summary=?, next=?, status=?, n_events=?, first_t=?, last_t=?, vec=?, people=?, updated=? WHERE id=?",
                  (summary, json.dumps(nxt), status, len(evs), evs[0]["t"], max(e["t"] for e in evs), v.tobytes(),
                   json.dumps(list(dict.fromkeys(ppl))[:12]), time.time(), tid))
    try:
        brain.delete_vectors("thread", f"{tid}")
        brain.upsert_vectors("thread", [(str(tid), datetime.fromtimestamp(evs[-1]["t"], TZ).strftime("%Y-%m-%d"),
                                         f"{th['title']}. {summary} Next: {'; '.join(nxt)}")])
    except Exception:
        pass


def pending(limit: int = 1) -> list[str]:
    """Summarised conversations not yet mapped (long ones only after their chapters exist), oldest first."""
    init()
    from . import chapters
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT v.id, v.minutes, v.words, v.n_chunks FROM conversations v LEFT JOIN thread_done d ON d.conv_id = v.id "
            "WHERE v.summarized_n = v.n_chunks AND v.summary != '' AND (d.conv_id IS NULL OR d.n_chunks != v.n_chunks) "
            "AND v.t1 < ? ORDER BY v.t0 LIMIT 50", (time.time() - 600,))]
        have_ch = {r[0] for r in c.execute("SELECT conv_id FROM chapters")} if c.execute(
            "SELECT 1 FROM sqlite_master WHERE name='chapters'").fetchone() else set()
    out = [r["id"] for r in rows if not chapters.eligible(r) or r["id"] in have_ch]
    return out[:limit]


def active(limit: int = 40) -> list[dict]:
    init()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, title, kind, status, summary, next, people, first_t, last_t, n_events FROM threads "
                                           "ORDER BY status='done', last_t DESC LIMIT ?", (limit,))]
    for r in rows:
        r["next"] = json.loads(r["next"] or "[]"); r["people"] = json.loads(r["people"] or "[]")
    return rows


def get(tid: int) -> dict | None:
    init()
    with db.conn() as c:
        th = c.execute("SELECT id, title, kind, status, summary, next, people, first_t, last_t, n_events FROM threads WHERE id=?", (tid,)).fetchone()
        if not th:
            return None
        th = dict(th)
        th["events"] = [dict(r) | {"conv_title": r["conv_title"]} for r in c.execute(
            "SELECT e.*, v.title AS conv_title FROM thread_events e LEFT JOIN conversations v ON v.id = e.conv_id "
            "WHERE e.thread_id=? ORDER BY e.t", (tid,))]
    th["next"] = json.loads(th["next"] or "[]"); th["people"] = json.loads(th["people"] or "[]")
    th["todos"] = related_todos(th)
    return th


def related_todos(th: dict, k: int = 8) -> list[dict]:
    """Open to-dos that belong to this matter (by meaning, same people)."""
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, direction, task, counterparty, due_date, day FROM commitments WHERE done=0 "
                                           "AND COALESCE(someday,0)=0 AND COALESCE(duty,0)=0 AND merged_into IS NULL ORDER BY day DESC LIMIT 150")] \
            if _has_col(c, "commitments", "someday") else []
    if not rows:
        return []
    q = _vec(f"{th['title']}. {th.get('summary') or ''}")
    V = brain.embed([f"{r['task']} {r['counterparty'] or ''}" for r in rows])
    sims = V @ q
    out = [r | {"sim": round(float(s), 2)} for r, s in zip(rows, sims) if s >= 0.55]
    return sorted(out, key=lambda r: -r["sim"])[:k]


def moved_on(day: str) -> list[dict]:
    """Threads with events on a day (for the evening review / morning brief)."""
    init()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT t.id, t.title, t.status, t.summary, t.next, e.kind, e.text FROM thread_events e JOIN threads t ON t.id = e.thread_id "
            "WHERE e.day=? ORDER BY e.t", (day,))]
    by: dict[int, dict] = {}
    for r in rows:
        b = by.setdefault(r["id"], {"id": r["id"], "title": r["title"], "status": r["status"], "summary": r["summary"],
                                    "next": json.loads(r["next"] or "[]"), "events": []})
        b["events"].append(f"{r['kind']}: {r['text']}")
    return list(by.values())


def merge(keep: int, gone: int):
    """Fold thread `gone` into `keep` (events, people), then re-write keep's state."""
    with db.conn() as c:
        a = c.execute("SELECT people FROM threads WHERE id=?", (keep,)).fetchone()
        b = c.execute("SELECT people FROM threads WHERE id=?", (gone,)).fetchone()
        if not a or not b:
            return
        ppl = list(dict.fromkeys(json.loads(a[0] or "[]") + json.loads(b[0] or "[]")))[:12]
        c.execute("UPDATE thread_events SET thread_id=? WHERE thread_id=?", (keep, gone))
        c.execute("UPDATE threads SET people=? WHERE id=?", (json.dumps(ppl), keep))
        c.execute("DELETE FROM threads WHERE id=?", (gone,))
    try:
        brain.delete_vectors("thread", str(gone))
    except Exception:
        pass
    refresh(keep)


def merge_pass(auto: float = 0.88, ask: float = 0.72) -> dict:
    """The same matter split into two threads: near-identical ones merge; likely ones become a Teach question."""
    from . import teach
    init()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, title, summary, vec, n_events FROM threads WHERE status != 'done' AND vec IS NOT NULL")]
    st = {"merged": 0, "asked": 0}
    gone = set()
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a["id"] in gone or b["id"] in gone:
                continue
            va, vb = np.frombuffer(a["vec"], dtype=np.float32), np.frombuffer(b["vec"], dtype=np.float32)
            if len(va) != len(vb):
                continue
            sim = float(va @ vb)
            keep, other = (a, b) if a["n_events"] >= b["n_events"] else (b, a)
            if sim >= auto:
                merge(keep["id"], other["id"]); gone.add(other["id"]); st["merged"] += 1
            elif sim >= ask:
                st["asked"] += teach.ask("thread_merge", f"threadmerge:{min(a['id'], b['id'])}:{max(a['id'], b['id'])}",
                                         "Same matter?", {"keep": keep["id"], "gone": other["id"], "a": keep["title"], "b": other["title"],
                                                          "a_now": (keep["summary"] or "")[:200], "b_now": (other["summary"] or "")[:200],
                                                          "similarity": round(sim, 2)}, priority=0.5)
    return st
