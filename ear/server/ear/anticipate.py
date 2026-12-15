"""Anticipation: what today will probably hold, learned from the last four weeks — and scored every night.

  people    who the user usually talks to on this weekday (and around when), with the open loops both ways to bring up
  meetings  recurring meetings/calls at a similar time on similar days (e.g. the 10:00 Teams stand-up), and who is in them
  due       his promises due today/tomorrow, and what others promised him for today
  habits    patterns worth a heads-up (reels after 23:00, late nights) — only when they happened on several days
Deterministic (counts over his own history, no model), so the morning brief can quote the evidence ("4 of the last
4 Fridays"). Each prediction is stored; score_day() checks at night whether it came true, and the hit rate is part
of the quality report.
"""
from __future__ import annotations
import json, statistics, time
from collections import defaultdict
from datetime import date, datetime, timedelta
from . import db
from .notes import TZ

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
  day TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, score REAL, detail TEXT, hit INTEGER, created REAL,
  PRIMARY KEY (day, kind, subject)
);
"""
LOOKBACK = 28
GENERIC = ("Speaker", "Room speaker", "Other", "Unknown", "Unidentified", "Media")


def init():
    with db.conn() as c:
        c.executescript(SCHEMA)


def _weekend(d: date) -> bool:
    return d.weekday() >= 5


def _named(speakers: list[str]) -> list[str]:
    return [s for s in speakers if s and s != "Me" and not s.startswith(GENERIC)]


def _history(day: str) -> tuple[list[dict], date, date]:
    d = date.fromisoformat(day)
    lo = d - timedelta(days=LOOKBACK)
    with db.conn() as c:
        convs = [dict(r) for r in c.execute(
            "SELECT id, day, t0, t1, source, counterparty, speakers, minutes, category FROM conversations "
            "WHERE day >= ? AND day < ? AND COALESCE(category,'') NOT IN ('media-background','fragment') ORDER BY t0",
            (lo.isoformat(), day))]
        first = c.execute("SELECT MIN(day) FROM conversations").fetchone()[0]
    start = max(lo, date.fromisoformat(first)) if first else d
    return convs, start, d


def _hhmm(ts_list: list[float]) -> str | None:
    if not ts_list:
        return None
    mins = [datetime.fromtimestamp(t, TZ).hour * 60 + datetime.fromtimestamp(t, TZ).minute for t in ts_list]
    m = int(statistics.median(mins))
    return f"{m // 60:02d}:{m % 60:02d}"


def likely_people(day: str, top: int = 6) -> list[dict]:
    convs, start, d = _history(day)
    days_seen = [start + timedelta(days=i) for i in range((d - start).days)]
    same_wd = [x for x in days_seen if x.weekday() == d.weekday()]
    same_cls = [x for x in days_seen if _weekend(x) == _weekend(d)]
    talked: dict[str, set] = defaultdict(set)
    times: dict[str, list] = defaultdict(list)
    for cv in convs:
        for p in _named(json.loads(cv["speakers"] or "[]")):
            talked[p].add(date.fromisoformat(cv["day"]))
            times[p].append(cv["t0"])
    out = []
    for p, ds in talked.items():
        if len(ds) < 2:
            continue
        wd_hits = sum(1 for x in same_wd if x in ds)
        cls_hits = sum(1 for x in same_cls if x in ds)
        cls_rate = cls_hits / max(1, len(same_cls))
        wd_rate = wd_hits / len(same_wd) if same_wd else cls_rate
        recent = any((d - x).days <= 3 for x in ds)
        score = 0.45 * wd_rate + 0.35 * cls_rate + 0.2 * recent
        if score < 0.45:
            continue
        why = (f"{wd_hits} of the last {len(same_wd)} {d:%A}s" if same_wd else "") or \
              f"{cls_hits} of the last {len(same_cls)} {'weekend days' if _weekend(d) else 'weekdays'}"
        out.append({"name": p, "score": round(score, 2), "why": why, "usually": _hhmm(times[p])})
    return sorted(out, key=lambda x: -x["score"])[:top]


def recurring_meetings(day: str) -> list[dict]:
    convs, start, d = _history(day)
    meets = [cv for cv in convs if cv["source"] in ("meeting", "call") and (cv["minutes"] or 0) >= 3]
    cls_days = [start + timedelta(days=i) for i in range((d - start).days) if _weekend(start + timedelta(days=i)) == _weekend(d)]
    groups: list[dict] = []
    for cv in meets:
        t = datetime.fromtimestamp(cv["t0"], TZ)
        m = t.hour * 60 + t.minute
        if _weekend(t.date()) != _weekend(d):
            continue
        g = next((g for g in groups if abs(g["m"] - m) <= 25 and g["source"] == cv["source"]), None)
        if not g:
            g = {"m": m, "source": cv["source"], "days": set(), "apps": defaultdict(int), "people": defaultdict(int), "mins": []}
            groups.append(g)
        g["days"].add(t.date())
        g["apps"][cv["counterparty"] or cv["source"]] += 1
        g["mins"].append(cv["minutes"] or 0)
        for p in _named(json.loads(cv["speakers"] or "[]")):
            g["people"][p] += 1
    out = []
    for g in groups:
        n = len(g["days"])
        recent = [x for x in cls_days if (d - x).days <= 7]
        hits_recent = sum(1 for x in recent if x in g["days"])
        if n < 2 or (recent and hits_recent / len(recent) < 0.4):
            continue
        app = max(g["apps"], key=g["apps"].get)
        tot = sum(g["apps"].values())
        out.append({"time": f"{g['m'] // 60:02d}:{g['m'] % 60:02d}", "app": app, "source": g["source"],
                    "why": f"{hits_recent} of the last {len(recent)} {'weekend days' if _weekend(d) else 'weekdays'}",
                    "typical_min": round(statistics.median(g["mins"])),
                    "with": [p for p, k in sorted(g["people"].items(), key=lambda x: -x[1]) if k / tot >= 0.5][:5],
                    "score": round(hits_recent / max(1, len(recent)), 2)})
    return sorted(out, key=lambda x: x["time"])


def _loops(names: list[str]) -> dict[str, dict]:
    out = {}
    with db.conn() as c:
        for n in names:
            rows = [dict(r) for r in c.execute(
                "SELECT direction, task, deadline, due_date FROM commitments WHERE done=0 AND counterparty LIKE ? "
                "AND day >= ? ORDER BY COALESCE(due_date,'9999') LIMIT 12", (f"%{n}%", (date.today() - timedelta(days=21)).isoformat()))]
            seen, owe, owed = set(), [], []
            for r in rows:
                k = r["task"].lower()[:60]
                if k in seen:
                    continue
                seen.add(k)
                (owe if r["direction"] == "by_me" else owed).append(r["task"] + (f" (due {r['due_date']})" if r["due_date"] else ""))
            out[n] = {"you_owe": owe[:4], "they_owe": owed[:4]}
    return out


def due(day: str) -> dict:
    tmr = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    with db.conn() as c:
        mine = [dict(r) for r in c.execute("SELECT DISTINCT task, counterparty, deadline, due_date FROM commitments WHERE done=0 "
                                           "AND direction='by_me' AND due_date IN (?,?) ORDER BY due_date LIMIT 10", (day, tmr))]
        theirs = [dict(r) for r in c.execute("SELECT DISTINCT task, counterparty, deadline, due_date FROM commitments WHERE done=0 "
                                             "AND direction='owed_to_me' AND due_date=? LIMIT 10", (day,))]
    return {"yours": mine, "owed_to_you": theirs}


def habits(day: str) -> list[str]:
    d = date.fromisoformat(day)
    lo = (d - timedelta(days=7)).isoformat()
    out = []
    with db.conn() as c:
        try:
            late = [dict(r) for r in c.execute("SELECT day, start, minutes, kind FROM media_log WHERE day >= ? AND day < ?", (lo, day))]
        except Exception:
            late = []
    nights = defaultdict(float)
    for r in late:
        h = datetime.fromtimestamp(r["start"], TZ).hour
        if (h >= 23 or h < 4) and r["kind"] in ("reels", "short videos", "series", "video", "movie"):
            nights[r["day"]] += r["minutes"]
    if len(nights) >= 3:
        out.append(f"Reels/videos after 23:00 on {len(nights)} of the last 7 nights (about {round(sum(nights.values()) / len(nights))} min each)")
    return out


def likely(day: str | None = None, store: bool = True) -> dict:
    """Everything the morning brief and the Today page need about the day ahead."""
    init()
    day = day or datetime.now(TZ).strftime("%Y-%m-%d")
    ppl = likely_people(day)
    meets = recurring_meetings(day)
    loops = _loops([p["name"] for p in ppl] + [n for m in meets for n in m["with"] if n not in {p["name"] for p in ppl}])
    lo = datetime.fromisoformat(day).replace(tzinfo=TZ).timestamp()
    with db.conn() as c:
        try:
            cal = [dict(r) for r in c.execute("SELECT title, start, attendees FROM calendar_events WHERE start BETWEEN ? AND ? ORDER BY start",
                                              (lo, lo + 86400))]
        except Exception:
            cal = []
    out = {"day": day,
           "people": [p | loops.get(p["name"], {}) for p in ppl],
           "meetings": [m | {"loops": {n: loops[n] for n in m["with"] if n in loops}} for m in meets],
           "calendar": [{"time": datetime.fromtimestamp(e["start"], TZ).strftime("%H:%M"), "title": e["title"]} for e in cal],
           "due": due(day), "habits": habits(day)}
    if store:
        with db.conn() as c:
            for p in ppl:
                c.execute("INSERT OR IGNORE INTO predictions(day, kind, subject, score, detail, created) VALUES (?,?,?,?,?,?)",
                          (day, "person", p["name"], p["score"], p["why"], time.time()))
            for m in meets:
                c.execute("INSERT OR IGNORE INTO predictions(day, kind, subject, score, detail, created) VALUES (?,?,?,?,?,?)",
                          (day, "meeting", f"{m['time']} {m['app']}", m["score"], m["why"], time.time()))
    return out


def score_day(day: str) -> dict:
    """Night: did the predictions come true? (person talked to that day; a meeting within 30 min of the usual time)."""
    init()
    with db.conn() as c:
        preds = [dict(r) for r in c.execute("SELECT * FROM predictions WHERE day=?", (day,))]
        convs = [dict(r) for r in c.execute("SELECT t0, source, speakers FROM conversations WHERE day=?", (day,))]
    talked = {p for cv in convs for p in _named(json.loads(cv["speakers"] or "[]"))}
    meet_mins = [datetime.fromtimestamp(cv["t0"], TZ).hour * 60 + datetime.fromtimestamp(cv["t0"], TZ).minute
                 for cv in convs if cv["source"] in ("meeting", "call")]
    hits = 0
    with db.conn() as c:
        for p in preds:
            if p["kind"] == "person":
                hit = p["subject"] in talked
            else:
                hh, mm = p["subject"].split()[0].split(":")
                hit = any(abs(m - (int(hh) * 60 + int(mm))) <= 30 for m in meet_mins)
            hits += hit
            c.execute("UPDATE predictions SET hit=? WHERE day=? AND kind=? AND subject=?", (int(hit), day, p["kind"], p["subject"]))
    return {"day": day, "predicted": len(preds), "came_true": hits}


def accuracy(days: int = 14) -> dict:
    init()
    since = (date.today() - timedelta(days=days)).isoformat()
    with db.conn() as c:
        r = c.execute("SELECT COUNT(*), SUM(hit) FROM predictions WHERE day >= ? AND hit IS NOT NULL", (since,)).fetchone()
    n, h = r[0] or 0, r[1] or 0
    return {"scored": n, "came_true": h, "rate": round(h / n, 2) if n else None}
