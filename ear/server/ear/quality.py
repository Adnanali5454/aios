"""Quality score: how often AIOS Ear gets things right, measured from the user's own corrections — every "Not mine",
every speaker fix, every rejected fact is an error signal. Weekly line to Telegram (with the weekly review) and a card
on the Status page; each week is stored so a regression shows up as a drop.

  to-dos        precision = 1 - (rejected as not mine / not a task) / created
  speakers      share of speech with a real name (The user or a person) and how many lines needed a manual fix
  voices        gold-set check: every named voice sample is identified using only the OTHER samples (leave-one-out),
                per model — if a change to thresholds or models makes this drop, it shows here
  transcripts   recordings that came out (done) vs rejected by the quality gate or failed
  memory        facts confirmed vs rejected
  predictions   morning "likely today" items that came true
"""
from __future__ import annotations
import json, time
from datetime import date, datetime, timedelta
from pathlib import Path
import numpy as np
from . import db
from .notes import TZ

SCHEMA = "CREATE TABLE IF NOT EXISTS quality (week TEXT PRIMARY KEY, data TEXT, created REAL);"
GENERIC = ("Speaker", "Room speaker", "Other", "Unknown", "Unidentified")
WEIGHTS = {"todo_precision": 0.25, "named_speech": 0.2, "voice_gold": 0.15, "transcript_success": 0.2,
           "fact_precision": 0.1, "prediction_rate": 0.1}


def voice_gold() -> dict:
    """Leave-one-out over named voice samples: can each be recognised from the person's OTHER recordings?"""
    from . import diarize
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT p.name, pp.vec, pp.source_chunk, COALESCE(pp.model, ?) AS model FROM person_prints pp "
                                           "JOIN people p ON p.id = pp.person_id", (diarize.LEGACY_TAG,))]
    out = {"tested": 0, "correct": 0, "by_model": {}}
    for model in {r["model"] for r in rows}:
        rs = [r | {"v": np.frombuffer(r["vec"], dtype=np.float32)} for r in rows if r["model"] == model]
        dims = {len(r["v"]) for r in rs}
        if len(dims) != 1:
            rs = [r for r in rs if len(r["v"]) == max(dims, key=lambda d: sum(len(x["v"]) == d for x in rs))]
        diarize.use(model)
        vp = diarize.load_prints(model)
        t = ok = 0
        for r in rs:
            others = [x for x in rs if x["source_chunk"] != r["source_chunk"]]
            if not any(x["name"] == r["name"] for x in others):
                continue                                         # only one recording of this person: nothing to test
            known: dict[str, list] = {}
            for x in others:
                known.setdefault(x["name"], []).append(x["v"])
            res = diarize.identify_voice(r["v"], vp if vp is not None and vp.shape[1] == len(r["v"]) else None,
                                         {k: np.vstack(v) for k, v in known.items()})
            t += 1; ok += int(res["who"] == r["name"])
        if t:
            out["by_model"][model.split("_")[0]] = {"tested": t, "correct": ok}
            out["tested"] += t; out["correct"] += ok
    out["rate"] = round(out["correct"] / out["tested"], 2) if out["tested"] else None
    return out


def report(days: int = 7) -> dict:
    end = date.today()
    start = end - timedelta(days=days)
    lo = datetime.combine(start, datetime.min.time(), TZ).timestamp()
    r: dict = {"from": start.isoformat(), "to": end.isoformat()}
    with db.conn() as c:
        made = c.execute("SELECT COUNT(DISTINCT lower(task)) FROM commitments WHERE day >= ?", (start.isoformat(),)).fetchone()[0]
        fb = dict(c.execute("SELECT verdict, COUNT(*) FROM todo_feedback WHERE created >= ? GROUP BY verdict", (lo,)).fetchall())
        rej = sum(fb.values())
        r["todos"] = {"kept": made, "rejected": rej, "not_mine": fb.get("not_mine", 0), "not_a_task": fb.get("not_a_task", 0)}
        r["todo_precision"] = round(made / (made + rej), 2) if made + rej else None     # rejected rows are deleted
        st = dict(c.execute("SELECT status, COUNT(*) FROM chunks WHERE received_at >= ? GROUP BY status", (lo,)).fetchall())
        good, bad = st.get("done", 0), st.get("failed", 0) + st.get("gate_failed", 0)
        r["transcripts"] = {"done": good, "rejected_or_failed": bad, "no_speech": st.get("no_speech", 0),
                            "duplicates_skipped": st.get("duplicate", 0) + st.get("covered", 0)}
        r["transcript_success"] = round(good / (good + bad), 2) if good + bad else None
        fixes = dict(c.execute("SELECT kind, COUNT(*) FROM events WHERE ts >= ? AND kind IN ('speaker_fixed','speaker_line_fixed') "
                               "GROUP BY kind", (lo,)).fetchall())
        paths = [x[0] for x in c.execute("SELECT transcript_path FROM chunks WHERE status='done' AND received_at >= ? AND transcript_path "
                                         "IS NOT NULL AND COALESCE(category,'') != 'media-background'", (lo,))]
        fstat = dict(c.execute("SELECT status, COUNT(*) FROM facts WHERE updated >= ? AND status IN ('confirmed','rejected') GROUP BY status",
                               (lo,)).fetchall())
        auto = c.execute("SELECT COUNT(*) FROM facts WHERE confirmed_by='auto' AND updated >= ?", (lo,)).fetchone()[0] \
            if "confirmed_by" in {x[1] for x in c.execute("PRAGMA table_info(facts)")} else 0
        n_chap = c.execute("SELECT COUNT(*) FROM chapters WHERE updated >= ?", (lo,)).fetchone()[0] \
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='chapters'").fetchone() else 0
    named = total = edited = 0.0
    for p in paths:
        try:
            for s in json.loads(Path(p).read_text(encoding="utf-8")).get("segments", []):
                if s.get("speaker") == "Media" or s.get("ctx") in ("media", "dictation"):
                    continue
                d = max(0.0, float(s.get("end") or 0) - float(s.get("start") or 0))
                total += d
                sp = s.get("speaker") or ""
                if sp and not sp.startswith(GENERIC):
                    named += d
                edited += bool(s.get("speaker_edited"))
        except Exception:
            pass
    r["speakers"] = {"speech_hours": round(total / 3600, 1), "named_share": round(named / total, 2) if total else None,
                     "lines_fixed_by_hand": int(edited), "voice_fixes": fixes.get("speaker_fixed", 0),
                     "line_fixes": fixes.get("speaker_line_fixed", 0)}
    r["named_speech"] = r["speakers"]["named_share"]
    conf, rj = fstat.get("confirmed", 0), fstat.get("rejected", 0)
    r["memory"] = {"confirmed": conf, "auto_confirmed": auto, "rejected": rj}
    r["fact_precision"] = round(conf / (conf + rj), 2) if conf + rj else None
    try:
        r["voice"] = voice_gold()
        r["voice_gold"] = r["voice"]["rate"]
    except Exception as e:
        r["voice"], r["voice_gold"] = {"error": str(e)}, None
    try:
        from . import anticipate
        r["predictions"] = anticipate.accuracy(days)
        r["prediction_rate"] = r["predictions"]["rate"]
    except Exception:
        r["prediction_rate"] = None
    r["chapters_built"] = n_chap
    with db.conn() as c:                              # the learning loop: what closed itself, what the user taught
        cols = {x[1] for x in c.execute("PRAGMA table_info(commitments)")}
        r["loops"] = {"auto_closed": c.execute("SELECT COUNT(*) FROM commitments WHERE done_by='auto' AND done_at >= ?", (lo,)).fetchone()[0]
                      if "done_by" in cols else 0,
                      "duplicates_merged": c.execute("SELECT COUNT(*) FROM commitments WHERE merged_into IS NOT NULL AND day >= ?",
                                                     (start.isoformat(),)).fetchone()[0] if "merged_into" in cols else 0}
        has_teach = c.execute("SELECT 1 FROM sqlite_master WHERE name='teach'").fetchone()
        r["teach"] = {"answered": c.execute("SELECT COUNT(*) FROM teach WHERE status='answered' AND answered_at >= ?", (lo,)).fetchone()[0],
                      "open": c.execute("SELECT COUNT(*) FROM teach WHERE status='open'").fetchone()[0]} if has_teach else {}
        r["threads"] = c.execute("SELECT COUNT(*) FROM threads WHERE status != 'done'").fetchone()[0] \
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='threads'").fetchone() else 0
    parts = {k: r[k] for k in WEIGHTS if r.get(k) is not None}
    w = sum(WEIGHTS[k] for k in parts)
    r["score"] = round(100 * sum(WEIGHTS[k] * v for k, v in parts.items()) / w) if w else None
    return r


def store(r: dict) -> dict:
    wk = f"{date.today().isocalendar()[0]}-W{date.today().isocalendar()[1]:02d}"
    with db.conn() as c:
        c.execute(SCHEMA)
        prev = c.execute("SELECT data FROM quality WHERE week < ? ORDER BY week DESC LIMIT 1", (wk,)).fetchone()
        c.execute("INSERT OR REPLACE INTO quality(week, data, created) VALUES (?,?,?)", (wk, json.dumps(r), time.time()))
    r["previous_score"] = json.loads(prev[0]).get("score") if prev else None
    return r


def line(r: dict) -> str:
    pct = lambda v: f"{round(v * 100)}%" if v is not None else "—"      # noqa: E731
    delta = ""
    if r.get("previous_score") is not None and r.get("score") is not None:
        d = r["score"] - r["previous_score"]
        delta = f" ({'+' if d >= 0 else ''}{d} vs last week)"
    return (f"🎯 Quality {r.get('score', '—')}/100{delta} · to-dos right {pct(r.get('todo_precision'))} "
            f"({r['todos']['rejected']} rejected) · speech named {pct(r.get('named_speech'))} "
            f"({r['speakers']['voice_fixes'] + r['speakers']['line_fixes']} speaker fixes) · voice check {pct(r.get('voice_gold'))} · "
            f"transcripts ok {pct(r.get('transcript_success'))} · predictions {pct(r.get('prediction_rate'))}"
            + (f" · {r['loops']['auto_closed']} to-dos closed themselves, {r['loops']['duplicates_merged']} duplicates merged" if r.get("loops") else "")
            + (f" · you answered {r['teach']['answered']} Teach questions" if (r.get("teach") or {}).get("answered") else ""))
