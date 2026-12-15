"""Aggregate KPIs for Mission Control (no names, no text): capture, alerts, loops, quality, backups."""
from __future__ import annotations
import json, time
from datetime import date, timedelta
from pathlib import Path
from . import alerts, config, db


def snapshot() -> dict:
    from .server import status_snapshot
    s = status_snapshot()
    now = time.time()
    wk = now - 7 * 86400
    out = {"minutes_today": s.get("minutes_today"), "chunks_today": s.get("chunks_today"), "gaps_today_min": s.get("gaps_today_min"),
           "queue": s.get("queue_depth"), "failures_24h": s.get("failures_24h"), "open_alerts": len(alerts.active_alerts())}
    with db.conn() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(commitments)")}
        live = "done=0 AND merged_into IS NULL AND COALESCE(someday,0)=0 AND COALESCE(duty,0)=0" + (" AND COALESCE(triage,0)=0" if "triage" in cols else "")
        out["commitments_today"] = c.execute("SELECT COUNT(*) FROM commitments WHERE day=? AND merged_into IS NULL", (date.today().isoformat(),)).fetchone()[0]
        out["open_by_me"] = c.execute(f"SELECT COUNT(*) FROM commitments WHERE {live} AND direction='by_me'").fetchone()[0]
        out["overdue_by_me"] = c.execute(f"SELECT COUNT(*) FROM commitments WHERE {live} AND direction='by_me' AND due_date < ?",
                                         (date.today().isoformat(),)).fetchone()[0]
        out["triage"] = c.execute("SELECT COUNT(*) FROM commitments WHERE done=0 AND triage=1 AND merged_into IS NULL").fetchone()[0] if "triage" in cols else 0
        out["loops_closed_7d"] = c.execute("SELECT COUNT(*) FROM commitments WHERE done=1 AND merged_into IS NULL AND done_at >= ?", (wk,)).fetchone()[0]
        out["loops_opened_7d"] = c.execute("SELECT COUNT(*) FROM commitments WHERE merged_into IS NULL AND day >= ?",
                                           ((date.today() - timedelta(days=7)).isoformat(),)).fetchone()[0]
        out["false_actions"] = 0                                            # no action bridges are live yet (Phase 4 gated)
    ev = Path.home() / "ai/ear-eval/data/history.jsonl"
    try:
        last = json.loads(ev.read_text().strip().splitlines()[-1])
        out["eval"] = {k: last.get(k) for k in ("precision", "owner_accuracy", "date_accuracy", "passes", "run")}
    except Exception:
        out["eval"] = None                                                  # no labelled sample scored yet
    try:
        b = json.loads((Path.home() / "ai/autostart/logs/ear-backup-status.json").read_text())
        out["backup_last"] = (b.get("backup") or {}).get("at"); out["backup_ok"] = (b.get("backup") or {}).get("ok")
        out["restore_drill_last"] = (b.get("drill") or {}).get("at"); out["restore_drill_ok"] = (b.get("drill") or {}).get("passed")
    except Exception:
        pass
    out["week_ago"] = _week_ago()
    return out


TREND = ("loops_closed_7d", "overdue_by_me", "open_by_me", "open_alerts", "gaps_today_min", "triage")


def _hist() -> Path:
    return config.cp("rollups", "kpi-history.jsonl")


def record() -> dict:
    """Once a day (the 23:50 run): keep that day's numbers so the strip can show trends."""
    snap = snapshot()
    snap.pop("week_ago", None)
    row = {"day": date.today().isoformat(), **{k: snap.get(k) for k in TREND + ("minutes_today", "commitments_today")}}
    h = _hist()
    lines = h.read_text().splitlines() if h.exists() else []
    lines = [l for l in lines if json.loads(l).get("day") != row["day"]] + [json.dumps(row)]
    h.write_text("\n".join(lines[-400:]) + "\n")
    return row


def _week_ago() -> dict | None:
    """The recorded numbers from 7 days ago (or the nearest earlier day within 10 days)."""
    try:
        rows = [json.loads(l) for l in _hist().read_text().splitlines() if l.strip()]
    except Exception:
        return None
    target = date.today() - timedelta(days=7)
    older = [r for r in rows if target - timedelta(days=3) <= date.fromisoformat(r["day"]) <= target]
    return older[-1] if older else None
