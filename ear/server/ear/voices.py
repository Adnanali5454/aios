"""Voice learning loop — the system gets better at "who is speaking" by itself.

1. Calls: the one other voice in a phone call is the contact -> name it and keep the voice sample.
2. Meetings: lines named from the meeting app's screen (Teams/Meet/Zoom "is speaking") become voice samples.
3. Recurring unknown voices: unnamed voices are grouped across recordings; a voice heard in several conversations on
   different days becomes a "Who is this?" card (with a short audio clip while the audio is still kept). Naming it once
   labels every recording in the group and keeps the voice for the future.
Voice vectors are only ever compared within the same model (see diarize.MODEL_TAG).
"""
from __future__ import annotations
import json, re, time
from pathlib import Path
import numpy as np
from . import alerts, db, diarize, people

SCHEMA = """CREATE TABLE IF NOT EXISTS voice_clusters (
  id INTEGER PRIMARY KEY AUTOINCREMENT, model TEXT, members TEXT, n INTEGER, days INTEGER, speech_s REAL,
  samples TEXT, guess TEXT, status TEXT DEFAULT 'pending', key TEXT, created REAL
);"""
SAME = {diarize.MEETING_TAG: 0.80, diarize.LEGACY_TAG: 0.93}      # same-voice similarity per model (conservative)
GENERIC = re.compile(r"^(Speaker [A-Z0-9]+|Room speaker [A-Z0-9]+)$")
MAX_PRINTS = 40


def init():
    with db.conn() as c:
        c.executescript(SCHEMA)


def _add_print(name: str, vec, chunk_id: str, label: str, model: str):
    pid = people.ensure(name)
    if not pid:
        return
    v = np.asarray(vec, dtype=np.float32); v /= (np.linalg.norm(v) + 1e-9)
    with db.conn() as c:
        c.execute("INSERT INTO person_prints(person_id, vec, source_chunk, label, created, model) VALUES (?,?,?,?,?,?)",
                  (pid, v.tobytes(), chunk_id, label, time.time(), model))
        ids = [r[0] for r in c.execute("SELECT id FROM person_prints WHERE person_id=? AND model=? ORDER BY created DESC", (pid, model))]
        for old in ids[MAX_PRINTS:]:                     # keep the freshest samples per person and model
            c.execute("DELETE FROM person_prints WHERE id=?", (old,))


# ---------------------------------------------------------------- 1. calls
def name_call_contact(chunk: dict) -> str | None:
    """A phone call with exactly one other substantial voice: that voice is the contact."""
    cp = (chunk.get("counterparty") or "").strip()
    if chunk.get("source") != "call" or not re.search(r"[A-Za-z]{2,}", cp) or cp.lower().startswith(("phone", "call", "unknown")):
        return None
    try:
        doc = json.loads(Path(chunk["transcript_path"]).read_text(encoding="utf-8"))
    except Exception:
        return None
    talk: dict = {}
    for s in doc.get("segments", []):
        lab = s.get("speaker") or ""
        if GENERIC.match(lab):
            talk[lab] = talk.get(lab, 0) + (s.get("end", 0) - s.get("start", 0))
    big = [l for l, sec in talk.items() if sec >= 8]
    if len(big) != 1:
        return None
    people.name_speaker(chunk["id"], big[0], cp)     # relabels this call + keeps the voice sample
    db.event("info", "voice_named_from_call", f"{big[0]} -> {cp}", chunk["id"])
    return cp


# ---------------------------------------------------------------- 2. meetings (screen names)
def learn_from_screen(chunk: dict, doc: dict) -> int:
    """Lines the meeting app itself attributed to someone -> clean voice samples for that person (meeting model)."""
    segs = [s for s in doc.get("segments", []) if s.get("screen_id") and s.get("speaker") not in (None, "Me")
            and (s.get("end", 0) - s.get("start", 0)) >= 3]
    if not segs:
        return 0
    embs = people._line_embeddings(chunk, segs[:20])
    n = 0
    for s, e in zip(segs, embs):
        if e is not None:
            _add_print(s["speaker"], e, chunk["id"], f"screen:{s.get('start', 0):.0f}", diarize.MEETING_TAG)
            n += 1
    return n


# ---------------------------------------------------------------- 3. recurring unknown voices
def discover(days: int = 14, min_convs: int = 3, min_days: int = 2, min_speech: float = 90) -> int:
    init()
    since = time.time() - days * 86400
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, source, start_epoch, received_at, transcript_path, audio_state, category FROM chunks "
                                           "WHERE status='done' AND transcript_path IS NOT NULL AND received_at > ?", (since,))]
        conv_of = {}
        for r in c.execute("SELECT id, chunk_ids FROM conversations"):
            for cid in json.loads(r["chunk_ids"] or "[]"):
                conv_of[cid] = r["id"]
        decided = {r[0] for r in c.execute("SELECT key FROM voice_clusters WHERE status != 'pending'") if r[0]}
    items = []
    for ch in rows:
        if ch["category"] == "media-background":
            continue
        try:
            doc = json.loads(Path(ch["transcript_path"]).read_text(encoding="utf-8"))
        except Exception:
            continue
        model, embs = diarize.doc_model(doc), diarize.doc_embeddings(doc)
        for lab, e in embs.items():
            if not GENERIC.match(lab):
                continue
            segs = [s for s in doc.get("segments", []) if s.get("speaker") == lab]
            sec = sum(s.get("end", 0) - s.get("start", 0) for s in segs)
            if sec < 10:
                continue
            best = max(segs, key=lambda s: len(s.get("text") or ""))
            v = np.asarray(e, dtype=np.float32); v /= (np.linalg.norm(v) + 1e-9)
            items.append({"chunk": ch["id"], "label": lab, "model": model, "v": v, "sec": sec,
                          "day": time.strftime("%Y-%m-%d", time.localtime(ch["start_epoch"] or ch["received_at"])),
                          "conv": conv_of.get(ch["id"], ch["id"]), "audio": ch["audio_state"] == "quarantine",
                          "sample": {"chunk": ch["id"], "start": best.get("start", 0), "end": best.get("end", 0), "text": (best.get("text") or "")[:160]}})
    clusters = []
    for it in sorted(items, key=lambda x: -x["sec"]):
        thr = SAME.get(it["model"], 0.9)
        best, bs = None, 0.0
        for cl in clusters:
            if cl["model"] != it["model"] or len(cl["c"]) != len(it["v"]):
                continue
            s = float(cl["c"] @ it["v"])
            if s > bs:
                best, bs = cl, s
        if best is not None and bs >= thr:
            best["m"].append(it)
            c = np.mean([x["v"] for x in best["m"]], axis=0); best["c"] = c / (np.linalg.norm(c) + 1e-9)
        else:
            clusters.append({"model": it["model"], "c": it["v"], "m": [it]})
    keep = []
    for cl in clusters:
        convs = {x["conv"] for x in cl["m"]}; dys = {x["day"] for x in cl["m"]}; sec = sum(x["sec"] for x in cl["m"])
        if len(convs) < min_convs or len(dys) < min_days or sec < min_speech:
            continue
        key = ",".join(sorted(f"{x['chunk']}|{x['label']}" for x in cl["m"]))[:2000]
        if key in decided:
            continue
        known = diarize.person_prints(cl["model"])
        guess = None
        if known:
            sc = sorted(((float(np.max(m @ cl["c"])), n) for n, m in known.items() if m.shape[1] == len(cl["c"])), reverse=True)
            if sc and sc[0][0] >= SAME.get(cl["model"], 0.9) - 0.05:
                guess = sc[0][1]
        samples = sorted([x["sample"] | {"audio": x["audio"]} for x in cl["m"]], key=lambda s: -len(s["text"]))[:3]
        keep.append((cl, len(convs), len(dys), sec, samples, guess, key))
    with db.conn() as c:
        c.execute("DELETE FROM voice_clusters WHERE status='pending'")
        for cl, nconv, nd, sec, samples, guess, key in sorted(keep, key=lambda k: -k[3])[:12]:
            c.execute("INSERT INTO voice_clusters(model, members, n, days, speech_s, samples, guess, status, key, created) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (cl["model"], json.dumps([{"chunk": x["chunk"], "label": x["label"]} for x in cl["m"]] + [{"centroid": [round(float(z), 5) for z in cl["c"]]}]),
                       nconv, nd, sec, json.dumps(samples, ensure_ascii=False), guess, "pending", key, time.time()))
    return len(keep)


def pending() -> list[dict]:
    init()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, model, n, days, speech_s, samples, guess FROM voice_clusters WHERE status='pending' ORDER BY speech_s DESC")]
    for r in rows:
        r["samples"] = json.loads(r["samples"] or "[]")
    return rows


def name_cluster(cid: int, name: str) -> dict:
    init()
    with db.conn() as c:
        r = c.execute("SELECT * FROM voice_clusters WHERE id=?", (cid,)).fetchone()
    if not r:
        return {"error": "not found"}
    members = json.loads(r["members"])
    centroid = next((m["centroid"] for m in members if "centroid" in m), None)
    changed = 0
    for m in members:
        if "chunk" not in m:
            continue
        ch = db.get_chunk(m["chunk"])
        doc = people._load_doc(ch) if ch else None
        if doc:
            changed += people._relabel_chunk(ch, doc, m["label"], name)
    if centroid and name.lower() not in ("me", "unknown voice", "media"):
        _add_print(name, centroid, "cluster:%d" % cid, "cluster", r["model"])
    with db.conn() as c:
        c.execute("UPDATE voice_clusters SET status='named', guess=? WHERE id=?", (name, cid))
    people._schedule_refresh([m["chunk"] for m in members if "chunk" in m])
    return {"ok": True, "lines": changed, "recordings": sum(1 for m in members if "chunk" in m)}


def dismiss(cid: int):
    with db.conn() as c:
        c.execute("UPDATE voice_clusters SET status='dismissed' WHERE id=?", (cid,))


def sample_clip(cid: int, i: int = 0) -> Path | None:
    """A ~6 s clip of the voice (only while the recording's audio is still kept)."""
    import subprocess, tempfile
    with db.conn() as c:
        r = c.execute("SELECT samples FROM voice_clusters WHERE id=?", (cid,)).fetchone()
    if not r:
        return None
    samples = json.loads(r["samples"] or "[]")
    for s in samples[i:] + samples[:i]:
        ch = db.get_chunk(s["chunk"])
        if not ch or ch.get("audio_state") != "quarantine" or not Path(ch["audio_path"]).exists():
            continue
        out = Path(tempfile.mkdtemp()) / "clip.m4a"
        dur = max(2.0, min(6.0, s["end"] - s["start"]))
        r2 = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(max(0, s["start"])), "-t", str(dur), "-i", ch["audio_path"],
                             "-ac", "1", "-c:a", "aac", "-b:a", "64k", str(out)], capture_output=True, timeout=60)
        if r2.returncode == 0 and out.exists():
            return out
    return None
