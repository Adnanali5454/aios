"""Goals (daily / weekly / monthly / yearly). Progress = where time actually went (conversations + Mac activity in the
goal's linked categories) and the commitments that serve it. Plans, morning priorities and the weekly review are
judged against these."""
from __future__ import annotations
import json, re, time
from datetime import datetime, timedelta
from . import brain, db

HORIZON_DAYS = {"daily": 1, "weekly": 7, "monthly": 30, "quarterly": 90, "yearly": 365}


def list_goals(include_done: bool = False) -> list[dict]:
    brain.init()
    with db.conn() as c:
        q = "SELECT * FROM goals" + ("" if include_done else " WHERE status='active'") + " ORDER BY created DESC"
        return [{**dict(r), "categories": json.loads(r["categories"] or "[]")} for r in c.execute(q)]


def upsert(g: dict) -> int:
    brain.init()
    cats = json.dumps(g.get("categories") or [])
    with db.conn() as c:
        if g.get("id"):
            c.execute("UPDATE goals SET title=?, horizon=?, categories=?, keywords=?, target_date=?, status=?, notes=? WHERE id=?",
                      (g["title"], g.get("horizon", "monthly"), cats, g.get("keywords", ""), g.get("target_date"),
                       g.get("status", "active"), g.get("notes"), g["id"]))
            return int(g["id"])
        return c.execute("INSERT INTO goals(title, horizon, categories, keywords, target_date, status, notes, created) VALUES (?,?,?,?,?,?,?,?)",
                         (g["title"], g.get("horizon", "monthly"), cats, g.get("keywords", ""), g.get("target_date"),
                          g.get("status", "active"), g.get("notes"), time.time())).lastrowid


def progress(goal: dict, days: int | None = None) -> dict:
    days = days or min(HORIZON_DAYS.get(goal["horizon"], 30), 30)
    since = (datetime.strptime(brain.now_day(), "%Y-%m-%d") - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    cats = goal["categories"] if isinstance(goal["categories"], list) else json.loads(goal["categories"] or "[]")
    kws = [k.strip().lower() for k in re.split(r"[,;]", goal.get("keywords") or "") if k.strip()]
    with db.conn() as c:
        convs = [dict(r) for r in c.execute("SELECT day, category, minutes, title, summary FROM conversations WHERE day >= ?", (since,))]
        acts = [dict(r) for r in c.execute("SELECT day, category, (end-start)/60.0 AS m, title FROM activity WHERE day >= ?", (since,))]
        ks = [dict(r) for r in c.execute(
            "SELECT k.*, ch.category AS conv_category FROM commitments k LEFT JOIN chunks ch ON ch.id = k.chunk_id WHERE k.day >= ?", (since,))]

    def hit(cat, text):
        return (cat in cats) or any(k in (text or "").lower() for k in kws)
    talk = sum(cv["minutes"] or 0 for cv in convs if hit(cv["category"], f"{cv['title']} {cv['summary']}"))
    work = sum(a["m"] or 0 for a in acts if hit(a["category"], a["title"]))
    total_talk = sum(cv["minutes"] or 0 for cv in convs) or 1
    total_work = sum(a["m"] or 0 for a in acts) or 1
    rel = [k for k in ks if any(w in (k["task"] or "").lower() for w in kws) or k.get("conv_category") in cats]
    by_day: dict[str, float] = {}
    for cv in convs:
        if hit(cv["category"], f"{cv['title']} {cv['summary']}"):
            by_day[cv["day"]] = by_day.get(cv["day"], 0) + (cv["minutes"] or 0)
    for a in acts:
        if hit(a["category"], a["title"]):
            by_day[a["day"]] = by_day.get(a["day"], 0) + (a["m"] or 0)
    days_left = None
    if goal.get("target_date"):
        days_left = (datetime.strptime(goal["target_date"], "%Y-%m-%d") - datetime.strptime(brain.now_day(), "%Y-%m-%d")).days
    return {"window_days": days, "talk_min": round(talk, 1), "work_min": round(work, 1),
            "share_of_talk_pct": round(100 * talk / total_talk, 1), "share_of_work_pct": round(100 * work / total_work, 1),
            "by_day": dict(sorted(by_day.items())), "open_commitments": [k for k in rel if not k["done"]][:20],
            "days_left": days_left}


def for_prompt() -> str:
    gs = list_goals()
    if not gs:
        return "(no goals set)"
    out = []
    for g in gs:
        p = progress(g, 7)
        out.append(f"- [{g['horizon']}] {g['title']}" + (f" (target {g['target_date']}, {p['days_left']} days left)" if g.get("target_date") else "")
                   + f" — last 7 days: {p['talk_min']:.0f} min talking + {p['work_min']:.0f} min on the Mac about it")
    return "\n".join(out)
