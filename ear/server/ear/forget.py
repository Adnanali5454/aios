"""Forget a conversation completely (privacy: deletion on request).

  python -m ear.forget <conversation id>            dry run: lists everything that would be removed
  python -m ear.forget <conversation id> --yes      removes it
  python -m ear.forget --person "<name>"            dry run for a person (see forget_person)
  python -m ear.forget --person "<name>" --yes      Ear stops recognising that person

Removes: the audio (inbox / quarantine), transcripts, chunk rows, the conversation, its to-dos (mine, owed, others),
chapters, thread events (threads left empty are deleted, others re-written), recap, speaker hints, diary lines,
search vectors and full-text rows, facts that came only from it, voice samples learned from it, and vault notes
(meeting minutes / call notes) that mention its recordings. Backups on the Scratch disk age out within 14 days
(the nightly mirror deletes files that no longer exist; DB snapshots roll off).
"""
from __future__ import annotations
import json, sys
from pathlib import Path
from . import config, db


def plan(conv_id: str) -> dict:
    with db.conn() as c:
        cv = c.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        if not cv:
            raise SystemExit(f"no conversation {conv_id}")
        cv = dict(cv)
        ids = json.loads(cv["chunk_ids"] or "[]")
        q = ",".join("?" * len(ids)) or "''"
        chunks = [dict(r) for r in c.execute(f"SELECT id, audio_path, transcript_path, extraction_path, note_path FROM chunks WHERE id IN ({q})", ids)]
        counts = {
            "commitments": c.execute(f"SELECT COUNT(*) FROM commitments WHERE conv_id=? OR chunk_id IN ({q})", (conv_id, *ids)).fetchone()[0],
            "commitments_other": c.execute("SELECT COUNT(*) FROM commitments_other WHERE conv_id=?", (conv_id,)).fetchone()[0],
            "thread_events": c.execute("SELECT COUNT(*) FROM thread_events WHERE conv_id=?", (conv_id,)).fetchone()[0],
            "observations": c.execute("SELECT COUNT(*) FROM observations WHERE conv_id=?", (conv_id,)).fetchone()[0],
            "facts": c.execute("SELECT COUNT(*) FROM facts WHERE source_conv=?", (conv_id,)).fetchone()[0],
            "voice_samples": c.execute(f"SELECT COUNT(*) FROM person_prints WHERE source_chunk IN ({q}) OR source_chunk=?", (*ids, conv_id)).fetchone()[0],
        }
    files = [p for ch in chunks for p in (ch["audio_path"], ch["transcript_path"], ch["extraction_path"], ch["note_path"]) if p and Path(p).exists()]
    for ch in chunks:                                      # transcript backups made by maintenance scripts
        if ch["transcript_path"]:
            files += [str(b) for b in Path(ch["transcript_path"]).parent.glob(Path(ch["transcript_path"]).name + ".bak-*")]
    notes = []
    vault = config.path("app_vault") / config.cfg()["paths"]["capture_notes"]
    if vault.exists():
        for n in vault.rglob("*.md"):
            try:
                t = n.read_text(encoding="utf-8")
            except Exception:
                continue
            if any(i in t for i in ids) or conv_id in t:
                notes.append(str(n))
    return {"conversation": {k: cv[k] for k in ("id", "day", "title", "minutes")}, "chunks": [c["id"] for c in chunks],
            "files": sorted(set(files)), "vault_notes": notes, "rows": counts}


def forget(conv_id: str) -> dict:
    p = plan(conv_id)
    ids = p["chunks"]
    q = ",".join("?" * len(ids)) or "''"
    with db.conn() as c:
        tids = [r[0] for r in c.execute("SELECT DISTINCT thread_id FROM thread_events WHERE conv_id=?", (conv_id,))]
        c.execute(f"DELETE FROM commitments WHERE conv_id=? OR chunk_id IN ({q})", (conv_id, *ids))
        for t, col in (("commitments_other", "conv_id"), ("thread_events", "conv_id"), ("observations", "conv_id"), ("chapters", "conv_id"),
                       ("speaker_hints", "conv_id"), ("thread_done", "conv_id"), ("facts", "source_conv")):
            try:
                c.execute(f"DELETE FROM {t} WHERE {col}=?", (conv_id,))
            except Exception:
                pass
        c.execute(f"DELETE FROM person_prints WHERE source_chunk IN ({q}) OR source_chunk=?", (*ids, conv_id))
        c.execute(f"DELETE FROM transcript_fts WHERE chunk_id IN ({q})", ids)
        for k in ("conv", "chap"):
            c.execute("DELETE FROM vectors WHERE kind=? AND (ref_id=? OR ref_id LIKE ?)", (k, conv_id, conv_id + "#%"))
            c.execute("DELETE FROM vec_fts WHERE kind=? AND (ref_id=? OR ref_id LIKE ?)", (k, conv_id, conv_id + "#%"))
        c.execute("DELETE FROM vectors WHERE kind='seg' AND ref_id LIKE ?", (conv_id + "|%",))
        c.execute("DELETE FROM vec_fts WHERE kind='seg' AND ref_id LIKE ?", (conv_id + "|%",))
        c.execute("DELETE FROM vectors WHERE kind='obs' AND ref_id LIKE ?", (f"%#{conv_id}",))
        c.execute("DELETE FROM vec_fts WHERE kind='obs' AND ref_id LIKE ?", (f"%#{conv_id}",))
        c.execute(f"DELETE FROM chunks WHERE id IN ({q})", ids)
        c.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
        db_event = (conv_id, len(ids))
    for f in p["files"] + p["vault_notes"]:
        Path(f).unlink(missing_ok=True)
    from . import threads
    for t in tids:
        threads.refresh(t)                                 # deletes a thread with no events left
    db.event("info", "conversation_forgotten", f"{db_event[0]} ({db_event[1]} recordings)")
    return p


def _person_chunks(name: str) -> list[dict]:
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, transcript_path, received_at, start_epoch FROM chunks WHERE transcript_path IS NOT NULL")]
    out = []
    for ch in rows:
        p = Path(ch["transcript_path"])
        try:
            if p.exists() and f'"{name}"' in p.read_text(encoding="utf-8"):
                out.append(ch)
        except Exception:
            continue
    return out


def plan_person(name: str) -> dict:
    """Everything that lets Ear recognise or profile one person (privacy: 'stop recognising me')."""
    from . import people
    name = people.canonical(name)
    with db.conn() as c:
        pr = c.execute("SELECT id, name FROM people WHERE name=?", (name,)).fetchone()
        pid = pr["id"] if pr else None
        rows = {
            "person_record": 1 if pr else 0,
            "voiceprints": c.execute("SELECT COUNT(*) FROM person_prints WHERE person_id=?", (pid,)).fetchone()[0] if pid else 0,
            "rejected_voice_samples": c.execute("SELECT COUNT(*) FROM person_negatives WHERE person_id=?", (pid,)).fetchone()[0] if pid else 0,
            "facts_about_them": c.execute("SELECT COUNT(*) FROM facts WHERE subject=?", (name,)).fetchone()[0],
            "voice_cluster_guesses": c.execute("SELECT COUNT(*) FROM voice_clusters WHERE guess=?", (name,)).fetchone()[0],
        }
    enroll = config.cp("enroll", name)
    chunks = _person_chunks(name)
    return {"person": name, "rows": rows, "enrolment_clips": sorted(str(f) for f in enroll.glob("*")) if enroll.exists() else [],
            "recordings_with_their_voice_label": len(chunks),
            "kept": "what was said (their name in to-dos, summaries, threads) stays; only recognition and profile go"}


def forget_person(name: str) -> dict:
    import shutil
    from . import convo, people
    from .notes import local_dt
    p = plan_person(name)
    name = p["person"]
    for ch in _person_chunks(name):                              # their lines become "Unknown voice"
        doc = json.loads(Path(ch["transcript_path"]).read_text(encoding="utf-8"))
        for seg in doc.get("segments") or []:
            if seg.get("speaker") == name:
                seg["speaker"] = "Unknown voice"; seg.pop("suggested", None)
            if seg.get("suggested") == name:
                seg.pop("suggested", None)
        sp = doc.get("speakers") or {}
        (sp.get("suggestions") or {}).update({k: None for k, v in (sp.get("suggestions") or {}).items() if (v or {}).get("name") == name})
        sp["suggestions"] = {k: v for k, v in (sp.get("suggestions") or {}).items() if v}
        sp["labels"] = sorted({seg.get("speaker") for seg in doc.get("segments") or [] if seg.get("speaker")})
        doc["speakers"] = sp
        Path(ch["transcript_path"]).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            convo.index_transcript(db.get_chunk(ch["id"]), f"{local_dt(db.get_chunk(ch['id'])):%Y-%m-%d}")
        except Exception:
            pass
    with db.conn() as c:
        pr = c.execute("SELECT id FROM people WHERE name=?", (name,)).fetchone()
        if pr:
            c.execute("DELETE FROM person_prints WHERE person_id=?", (pr["id"],))
            c.execute("DELETE FROM person_negatives WHERE person_id=?", (pr["id"],))
            c.execute("DELETE FROM people WHERE id=?", (pr["id"],))
        c.execute("DELETE FROM facts WHERE subject=?", (name,))
        c.execute("UPDATE voice_clusters SET guess=NULL WHERE guess=?", (name,))
        for r in c.execute("SELECT id, speakers FROM conversations WHERE speakers LIKE ?", (f'%"{name}"%',)).fetchall():
            sp = sorted({("Unknown voice" if x == name else x) for x in json.loads(r["speakers"] or "[]")})
            c.execute("UPDATE conversations SET speakers=? WHERE id=?", (json.dumps(sp), r["id"]))
    enroll = config.cp("enroll", name)
    if enroll.exists():
        shutil.rmtree(enroll, ignore_errors=True)
    db.event("info", "person_forgotten", f"{name}: {p['rows']['voiceprints']} voiceprints, {p['recordings_with_their_voice_label']} recordings relabelled")
    return p


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    if sys.argv[1] == "--person":
        who = sys.argv[2]
        res = forget_person(who) if "--yes" in sys.argv else plan_person(who)
        print(("DONE" if "--yes" in sys.argv else "DRY RUN (add --yes)") + "\n" + json.dumps(res, indent=1))
        raise SystemExit(0)
    res = forget(sys.argv[1]) if "--yes" in sys.argv else plan(sys.argv[1])
    print(("REMOVED" if "--yes" in sys.argv else "DRY RUN (add --yes to remove)") + "\n" + json.dumps(res, indent=1))
