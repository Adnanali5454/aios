"""Teach: the few questions a day that make AIOS Ear fit the user's real life.

The system knows where it is unsure. Instead of guessing silently, it asks — one tap each — and every answer
changes what it does next:
  voice_confirm  "Is this Maya?" (with a 6-second clip) for voices the phone's weaker voice model named on its own.
                 Yes -> a confirmed sample (the voice is recognised better); No -> the lines are fixed, and the voice
                 becomes a NEGATIVE sample: it is never given that name again.
  relation       "Who is Alex to you?" — colleague / family / friend / candidate or student / mentor / client …
                 Relations are used by every summary, to-do and brief (family chat is not a work meeting).
  todo_done      "Looks done — is it?" when later speech or screens suggest a to-do was completed.
Cards are ranked by how much the answer improves things; each is asked once.
"""
from __future__ import annotations
import json, re, subprocess, tempfile, time
from datetime import date, timedelta
from pathlib import Path
import numpy as np
from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS teach (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL UNIQUE, question TEXT NOT NULL, data TEXT,
  priority REAL DEFAULT 0.5, status TEXT DEFAULT 'open', answer TEXT, created REAL, answered_at REAL
);
CREATE INDEX IF NOT EXISTS teach_open ON teach(status, priority);
"""
RELATIONS = ["colleague", "manager", "team member", "family", "friend", "candidate / student", "mentor", "client", "vendor", "other"]
CONFIRMED_ENOUGH = 6          # phone-model samples after which a person stops needing confirmation


def init():
    with db.conn() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(people)")}
        if "relation_source" not in cols:
            c.execute("ALTER TABLE people ADD COLUMN relation_source TEXT")


CAPS = {"todo_owner": 6, "todo_done": 8, "todo_person": 6}      # never a wall of questions


def ask(kind: str, key: str, question: str, data: dict, priority: float = 0.5) -> bool:
    init()
    with db.conn() as c:
        if kind in CAPS and c.execute("SELECT COUNT(*) FROM teach WHERE status='open' AND kind=?", (kind,)).fetchone()[0] >= CAPS[kind]:
            return False
        return c.execute("INSERT OR IGNORE INTO teach(kind, key, question, data, priority, created) VALUES (?,?,?,?,?,?)",
                         (kind, key, question, json.dumps(data, ensure_ascii=False), priority, time.time())).rowcount > 0


def _prune():
    """Questions about to-dos that no longer exist (re-extracted, rejected, done) are withdrawn."""
    with db.conn() as c:
        c.execute("UPDATE teach SET status='stale' WHERE status='open' AND kind IN ('todo_owner','todo_done','todo_person') AND "
                  "CAST(json_extract(data,'$.todo_id') AS INTEGER) NOT IN (SELECT id FROM commitments WHERE done=0)")
        # "Who is this for?" only matters while the item waits in Triage (Your own promises no longer do)
        c.execute("UPDATE teach SET status='stale' WHERE status='open' AND kind='todo_person' AND "
                  "CAST(json_extract(data,'$.todo_id') AS INTEGER) IN (SELECT id FROM commitments WHERE COALESCE(triage,0)=0)")


def pending(limit: int = 12) -> list[dict]:
    init()
    _prune()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM teach WHERE status='open' ORDER BY priority DESC, created DESC LIMIT ?", (limit,))]
    for r in rows:
        r["data"] = json.loads(r["data"] or "{}")
        if r["kind"] == "relation":
            r["options"] = RELATIONS
    return rows


def count() -> int:
    init()
    _prune()
    with db.conn() as c:
        return c.execute("SELECT COUNT(*) FROM teach WHERE status='open'").fetchone()[0]


# ------------------------------------------------------------------ generating questions
def _doc(chunk: dict) -> dict | None:
    try:
        return json.loads(Path(chunk["transcript_path"]).read_text(encoding="utf-8"))
    except Exception:
        return None


def _confirmed(person: str, model: str) -> int:
    with db.conn() as c:
        return c.execute("SELECT COUNT(*) FROM person_prints pp JOIN people p ON p.id = pp.person_id WHERE p.name=? AND pp.model=? "
                         "AND pp.label LIKE 'confirmed:%'", (person, model)).fetchone()[0]


def generate(days: int = 3) -> int:
    """Create today's questions (idempotent: each question is asked once)."""
    from . import diarize
    init()
    made = 0
    since = time.time() - days * 86400
    with db.conn() as c:
        chunks = [dict(r) for r in c.execute(
            "SELECT id, source, transcript_path, audio_state, COALESCE(start_epoch, received_at) AS t0 FROM chunks WHERE status='done' "
            "AND source IN ('ambient','call') AND transcript_path IS NOT NULL AND COALESCE(start_epoch, received_at) > ? "
            "AND COALESCE(category,'') != 'media-background' ORDER BY t0", (since,))]
    best: dict[tuple, dict] = {}
    for ch in chunks:
        doc = _doc(ch)
        if not doc:
            continue
        sp = doc.get("speakers") or {}
        model = sp.get("emb_model") or diarize.LEGACY_TAG
        if model == diarize.MEETING_TAG:
            continue                                   # meeting voices come with names from the screen
        embs = sp.get("embeddings") or {}
        sugg = sp.get("suggestions") or {}
        lines: dict[tuple, list] = {}                  # (person asked about, current label, embedding key) -> lines
        for i, s in enumerate(doc.get("segments", [])):
            lab = s.get("speaker") or ""
            if s.get("suggested") and s.get("emb_label") in embs:          # unconfirmed match kept as a suggestion
                lines.setdefault((s["suggested"], lab, s["emb_label"]), []).append((i, s))
            elif lab in sugg and lab in embs:                               # new recordings: "Speaker A, maybe Ravi"
                lines.setdefault((sugg[lab]["name"], lab, lab), []).append((i, s))
            elif lab and lab not in ("Me", "Media", "Unknown voice") and not re.match(r"^(Speaker|Room speaker|Other)", lab) \
                    and not s.get("speaker_edited") and lab in embs:
                lines.setdefault((lab, lab, lab), []).append((i, s))
        day = date.fromtimestamp(ch["t0"]).isoformat()
        for (who, lab, ek), ls in lines.items():
            if len(ls) < 2 or _confirmed(who, model) >= CONFIRMED_ENOUGH:
                continue
            k = (who, day)
            talk = sum(float(s["end"]) - float(s["start"]) for _, s in ls)
            if k not in best or talk > best[k]["talk"]:
                best[k] = {"talk": talk, "chunk": ch["id"], "label": lab, "suggest": who if who != lab else None,
                           "emb_label": ek, "model": model, "day": day,
                           "clip": [float(ls[0][1]["start"]), float(ls[0][1]["end"])],
                           "audio": ch.get("audio_state") == "quarantine",
                           "lines": [s["text"][:140] for _, s in ls[:3]]}
    with db.conn() as c:
        rel = {r[0]: r[1] for r in c.execute("SELECT name, relation FROM people")}
    for (who, day), b in best.items():
        made += ask("voice_confirm", f"voice:{who}:{day}", _voice_q(who, day, rel.get(who)), b,
                    priority=0.9 if b["audio"] else 0.6)
    made += _voice_conflicts()
    with db.conn() as c:                              # triage: a to-do with no person yet ("Who is this for?")
        tri = [dict(r) for r in c.execute("SELECT id, direction, task, source_quote, day FROM commitments WHERE done=0 AND triage=1 "
                                          "AND merged_into IS NULL ORDER BY day DESC LIMIT 12")] \
            if "triage" in {x[1] for x in c.execute("PRAGMA table_info(commitments)")} else []
    for k in tri:
        q = (f"Who is this for? “{k['task']}”" if k["direction"] == "by_me" else f"Who owes you this? “{k['task']}”")
        made += ask("todo_person", f"todo_person:{k['id']}", q, {"todo_id": k["id"], "direction": k["direction"],
                                                                  "quote": (k["source_quote"] or "")[:240], "day": k["day"]}, priority=0.5)
    # who is who: people the user talks to often, with no relation yet
    with db.conn() as c:
        ppl = [dict(r) for r in c.execute("SELECT name, relation FROM people WHERE hidden=0 AND (relation IS NULL OR relation='' "
                                          "OR relation_source='auto')")]
    from . import people
    for p in ppl:
        pr = people.profile(p["name"]) or {}
        n = len(pr.get("conversations") or [])
        if n >= 2:
            made += ask("relation", f"relation:{p['name']}", f"Who is {p['name']} to you?",
                        {"name": p["name"], "conversations": n, "recent": [cv.get("title") for cv in (pr.get("conversations") or [])[:3]]},
                        priority=min(0.85, 0.4 + n / 30))
    return made


def _voice_q(name: str, day: str, relation: str | None) -> str:
    """Context makes the answer easy: where/when it was heard, and what the user said this person is to him."""
    from datetime import date as _d
    d = _d.fromisoformat(day)
    q = f"Is this {name}? — heard on your phone, {d:%a %d %b}"
    if relation:
        art = "" if relation in ("family", "other") else ("an " if relation[:1] in "aeiou" else "a ")
        q += f" (you said {name} is {art}{relation})"
    return q


def _voice_conflicts() -> int:
    """Two samples with the same name that sound nothing alike (similarity < 0.3 on the same model): one of them is
    someone else. Found by the quality check's leave-one-out test — ask which one."""
    made = 0
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT pp.id, p.name, pp.vec, pp.source_chunk, pp.label, pp.model, pp.created FROM person_prints pp "
                                           "JOIN people p ON p.id = pp.person_id WHERE pp.model IS NOT NULL ORDER BY pp.created")]
        titles = {}
        for r in rows:
            src = r["source_chunk"] or ""
            v = c.execute("SELECT title, day FROM conversations WHERE id=? OR chunk_ids LIKE ?", (src, f'%"{src}"%')).fetchone()
            titles[r["id"]] = f"{v['title']} ({v['day']})" if v else src
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a["name"] != b["name"] or a["model"] != b["model"] or a["source_chunk"] == b["source_chunk"]:
                continue
            va, vb = np.frombuffer(a["vec"], dtype=np.float32), np.frombuffer(b["vec"], dtype=np.float32)
            if len(va) != len(vb) or float(va @ vb) >= 0.3:
                continue
            made += ask("voice_conflict", f"voiceconflict:{a['name']}:{a['source_chunk']}:{b['source_chunk']}",
                        f"Two different voices are both called {a['name']} — same person?",
                        {"name": a["name"], "a": {"id": a["id"], "where": titles[a["id"]], "chunk": a["source_chunk"], "label": a["label"]},
                         "b": {"id": b["id"], "where": titles[b["id"]], "chunk": b["source_chunk"], "label": b["label"]},
                         "similarity": round(float(va @ vb), 2)}, priority=0.95)
    return made


# ------------------------------------------------------------------ answers
def answer(tid: int, choice: str, text: str | None = None) -> dict:
    init()
    with db.conn() as c:
        r = c.execute("SELECT * FROM teach WHERE id=?", (tid,)).fetchone()
    if not r:
        return {"error": "not found"}
    r = dict(r); d = json.loads(r["data"] or "{}")
    out = {"ok": True}
    if choice == "skip":
        pass
    elif r["kind"] == "voice_confirm":
        out = _voice_answer(d, choice, (text or "").strip())
    elif r["kind"] == "relation":
        rel = (text or choice or "").strip()
        with db.conn() as c:
            c.execute("UPDATE people SET relation=?, relation_source='me' WHERE name=?", (rel, d["name"]))
        out["relation"] = rel
    elif r["kind"] == "voice_conflict":
        # choice: "same" | "a_wrong" | "b_wrong" (text = who that one really is, optional)
        if choice in ("a_wrong", "b_wrong"):
            bad = d["a"] if choice == "a_wrong" else d["b"]
            with db.conn() as c:                        # every sample of that name from that recording
                c.execute("DELETE FROM person_prints WHERE source_chunk=? AND person_id=(SELECT id FROM people WHERE name=?)",
                          (bad.get("chunk"), d["name"]))
            ch = db.get_chunk(bad.get("chunk") or "")
            if ch:                                      # a single recording: fix its lines too
                from . import people
                try:
                    people.rename_speaker(ch["id"], d["name"], (text or "").strip() or "Unknown voice")
                except Exception:
                    pass
            out["removed"] = bad["where"]
    elif r["kind"] == "thread_merge":
        if choice == "same":
            from . import threads
            threads.merge(d["keep"], d["gone"])
    elif r["kind"] == "todo_person":
        from . import todos
        who = (text or "").strip()
        if choice == "mine":                           # Your own to-do
            with db.conn() as c:
                c.execute("UPDATE commitments SET triage=0, kind='self_todo' WHERE id=?", (d["todo_id"],))
        elif choice == "person" and who:
            from . import people
            with db.conn() as c:
                c.execute("UPDATE commitments SET counterparty=?, triage=0 WHERE id=?", (people.canonical(who), d["todo_id"]))
        elif choice in ("not_mine", "not_a_task"):
            todos.reject(d["todo_id"], choice)
        out["person"] = who or choice
    elif r["kind"] == "todo_owner":
        from . import todos
        if choice == "yes":
            with db.conn() as c:
                c.execute("UPDATE commitments SET verified=1, confidence='high' WHERE id=?", (d["todo_id"],))
        elif choice in ("not_mine", "not_a_task"):
            todos.reject(d["todo_id"], choice)            # removed + remembered as an example the extractor avoids
    elif r["kind"] == "todo_done":
        if choice == "yes":
            with db.conn() as c:
                c.execute("UPDATE commitments SET done=1, done_at=?, done_by='me', done_evidence=? WHERE id=?",
                          (time.time(), json.dumps(d.get("proof") or {}, ensure_ascii=False), d["todo_id"]))
    with db.conn() as c:
        c.execute("UPDATE teach SET status=?, answer=?, answered_at=? WHERE id=?",
                  ("skipped" if choice == "skip" else "answered", json.dumps({"choice": choice, "text": text}), time.time(), tid))
    return out


def _suggestion_answer(d: dict, chunk: dict, doc: dict, choice: str, name: str) -> dict:
    """Answer to "Is this <suggested person>?" for lines that stayed unknown (one voice sample is not enough to name)."""
    from . import convo, people
    from .notes import local_dt
    who = d["suggest"]
    emb = ((doc.get("speakers") or {}).get("embeddings") or {}).get(d.get("emb_label") or d["label"])
    with db.conn() as c:
        pid = (c.execute("SELECT id FROM people WHERE name=?", (who,)).fetchone() or [None])[0]
    mine = [s for s in doc["segments"] if s.get("speaker") == d["label"] and
            (s.get("suggested") == who or ((doc.get("speakers") or {}).get("suggestions") or {}).get(d["label"], {}).get("name") == who)]
    new = who if choice == "yes" else (name or None)
    for s in mine:
        s.pop("suggested", None)
        if new:
            s["speaker"] = new; s["speaker_edited"] = True
    if choice == "yes" and emb is not None and pid:
        with db.conn() as c:
            c.execute("INSERT INTO person_prints(person_id, vec, source_chunk, label, created, model) VALUES (?,?,?,?,?,?)",
                      (pid, np.array(emb, dtype=np.float32).tobytes(), d["chunk"], f"confirmed:{d['chunk']}", time.time(), d["model"]))
    elif choice == "no" and emb is not None and pid:
        with db.conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS person_negatives (id INTEGER PRIMARY KEY AUTOINCREMENT, person_id INTEGER NOT NULL, "
                      "vec BLOB NOT NULL, model TEXT, source_chunk TEXT, created REAL)")
            c.execute("INSERT INTO person_negatives(person_id, vec, model, source_chunk, created) VALUES (?,?,?,?,?)",
                      (pid, np.array(emb, dtype=np.float32).tobytes(), d["model"], d["chunk"], time.time()))
    if new and new not in ("Unknown voice",):
        people.ensure(new)
    doc.setdefault("speakers", {})["labels"] = sorted({s.get("speaker") for s in doc["segments"] if s.get("speaker")})
    Path(chunk["transcript_path"]).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    convo.index_transcript(chunk, f"{local_dt(chunk):%Y-%m-%d}")
    with db.conn() as c:
        c.execute("UPDATE conversations SET summarized_n=0 WHERE chunk_ids LIKE ?", (f'%"{chunk["id"]}"%',))
    return {"ok": True, "renamed_to": new or "Unknown voice", "recordings_fixed": 1, "learned": choice == "yes" and emb is not None}


def _voice_answer(d: dict, choice: str, name: str) -> dict:
    from . import people
    chunk = db.get_chunk(d["chunk"])
    doc = _doc(chunk) if chunk else None
    if not doc:
        return {"ok": False, "error": "recording not found"}
    if d.get("suggest"):
        return _suggestion_answer(d, chunk, doc, choice, name)
    emb = ((doc.get("speakers") or {}).get("embeddings") or {}).get(d["label"])
    with db.conn() as c:
        pid = (c.execute("SELECT id FROM people WHERE name=?", (d["label"],)).fetchone() or [None])[0]
    if choice == "yes":
        if emb is not None and pid:
            with db.conn() as c:
                c.execute("INSERT INTO person_prints(person_id, vec, source_chunk, label, created, model) VALUES (?,?,?,?,?,?)",
                          (pid, np.array(emb, dtype=np.float32).tobytes(), d["chunk"], f"confirmed:{d['chunk']}", time.time(), d["model"]))
        return {"ok": True, "learned": emb is not None}
    # No: this voice is NOT them. Fix the lines (to the right name if given) and never make that match again.
    if emb is not None and pid:
        with db.conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS person_negatives (id INTEGER PRIMARY KEY AUTOINCREMENT, person_id INTEGER NOT NULL, "
                      "vec BLOB NOT NULL, model TEXT, source_chunk TEXT, created REAL)")
            c.execute("INSERT INTO person_negatives(person_id, vec, model, source_chunk, created) VALUES (?,?,?,?,?)",
                      (pid, np.array(emb, dtype=np.float32).tobytes(), d["model"], d["chunk"], time.time()))
    new = name or "Unknown voice"
    fixed = [d["chunk"]]
    people.rename_speaker(d["chunk"], d["label"], new)
    # the same wrong match elsewhere that day: lines of this "person" whose voice is closer to the rejected one
    if emb is not None:
        e0 = np.array(emb, dtype=np.float32)
        lo = time.mktime(date.fromisoformat(d["day"]).timetuple())
        with db.conn() as c:
            rows = [dict(x) for x in c.execute("SELECT id, transcript_path FROM chunks WHERE status='done' AND id != ? AND "
                                                "COALESCE(start_epoch, received_at) BETWEEN ? AND ?", (d["chunk"], lo, lo + 86400))]
        for ch in rows:
            dd = _doc(ch)
            e = (((dd or {}).get("speakers") or {}).get("embeddings") or {}).get(d["label"])
            if e is not None and len(e) == len(e0) and float(np.dot(np.array(e, dtype=np.float32), e0)) >= 0.8:
                people.rename_speaker(ch["id"], d["label"], new)
                fixed.append(ch["id"])
    return {"ok": True, "renamed_to": new, "recordings_fixed": len(fixed)}


def clip(tid: int) -> Path | None:
    """~6 s of the voice in question (while the recording's audio is still kept, 72 h)."""
    with db.conn() as c:
        r = c.execute("SELECT data FROM teach WHERE id=?", (tid,)).fetchone()
    if not r:
        return None
    d = json.loads(r["data"] or "{}")
    ch = db.get_chunk(d.get("chunk") or "")
    if not ch or ch.get("audio_state") != "quarantine" or not Path(ch["audio_path"]).exists():
        return None
    a, b = d.get("clip") or [0, 6]
    out = Path(tempfile.mkdtemp()) / "clip.m4a"
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(max(0, a)), "-t", str(max(2.0, min(8.0, b - a))),
                        "-i", ch["audio_path"], "-ac", "1", "-c:a", "aac", "-b:a", "64k", str(out)], capture_output=True, timeout=60)
    return out if p.returncode == 0 and out.exists() else None
