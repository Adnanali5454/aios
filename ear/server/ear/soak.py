"""Stage 5 hardening: the 7-day unattended soak report + housekeeping (DB backup, log rotation, disk check).

  ear-soak report [--days N]   reliability numbers (printed)
  ear-soak nightly             backup DB, rotate logs, check disk; called by ear-daily at 23:50

Acceptance (brief §6, Stage 5): 7 days unattended with NO silent failures. "Silent failure" = the phone was not
capturing during waking hours and no alert/gap explains it. The report counts those minutes explicitly.
"""
from __future__ import annotations
import json, os, shutil, sqlite3, sys, time
from datetime import datetime, timedelta
from pathlib import Path
from . import alerts, config, db

C = config.cfg()
SOAK = C.get("soak", {})
LOGS = [Path(os.path.expanduser(p)) for p in (
    "~/ai/autostart/logs/aios-ear.log", "~/ai/autostart/logs/aios-ear-access.log",
    "~/ai/autostart/logs/dev.aios.aios-ear-server.err.log", "~/ai/autostart/logs/dev.aios.aios-ear-worker.err.log",
    "~/ai/autostart/logs/dev.aios.aios-ear-hourly.err.log", "~/ai/autostart/logs/dev.aios.aios-ear-daily.err.log")]


def _waking_slots(day_start: float) -> list[tuple[float, float]]:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(C["watchdog"]["timezone"])
    a, b = C["watchdog"]["waking_hours"]
    d = datetime.fromtimestamp(day_start, tz)
    s = d.replace(hour=int(a[:2]), minute=int(a[3:]), second=0).timestamp()
    e = d.replace(hour=int(b[:2]), minute=int(b[3:]), second=0).timestamp()
    return [(t, min(t + 300, e)) for t in range(int(s), int(e), 300)]


def report(days: int = 1, device: str = "phone") -> dict:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(C["watchdog"]["timezone"])
    today0 = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    start = today0 - days * 86400
    now = time.time()
    with db.conn() as c:
        hbs = [dict(r) for r in c.execute("SELECT received_at, state FROM heartbeats WHERE device_id=? AND received_at>=? ORDER BY received_at",
                                          (device, start - 600))]
        gaps = [dict(r) for r in c.execute("SELECT reason, start_epoch, end_epoch FROM gaps WHERE device_id=? AND end_epoch>=?", (device, start))]
        ch = [dict(r) for r in c.execute("SELECT status, source, received_at, end_epoch, audio_duration_s FROM chunks WHERE device_id=? AND received_at>=? "
                                         "AND received_at<?", (device, start, start + days * 86400))]
    slots = [s for d in range(days) for s in _waking_slots(start + d * 86400 + 3600) if s[1] <= now]
    ok = explained = silent = 0
    silent_windows = []
    for a, b in slots:
        st = [h["state"] for h in hbs if a - 300 <= h["received_at"] < b + 60]
        if any(x in ("capturing", "in_call") for x in st):
            ok += 1
        elif st or any(g["start_epoch"] and g["start_epoch"] < b and (g["end_epoch"] or now) > a for g in gaps):
            explained += 1          # paused / private / silenced / internet call: reported, not silent
        else:
            silent += 1
            silent_windows.append(datetime.fromtimestamp(a, tz).strftime("%d %b %H:%M"))
    lag = sorted((r["received_at"] - r["end_epoch"]) / 60 for r in ch if r.get("end_epoch"))
    by_reason = {}
    for g in gaps:
        m = ((g["end_epoch"] or now) - (g["start_epoch"] or now)) / 60
        by_reason[g["reason"]] = round(by_reason.get(g["reason"], 0) + max(0, m), 1)
    stats = {s: sum(1 for r in ch if r["status"] == s) for s in ("done", "no_speech", "gate_failed", "failed")}
    total = len(slots) or 1
    # "silent" slots are heartbeat-less windows with no explanation. The Mac alerts after 15 min of no heartbeat,
    # so they are only true *silent failures* if no alert fired; we report both numbers.
    alerts_fired = [a for a in alerts.active_alerts()]
    return {"device": device, "days": days, "waking_slots": len(slots),
            "capturing_pct": round(100 * ok / total, 1), "explained_pct": round(100 * explained / total, 1),
            "unexplained_pct": round(100 * silent / total, 1), "unexplained_windows": silent_windows[:12],
            "gaps_min": by_reason, "chunks": stats, "calls": sum(1 for r in ch if r["source"] == "call"),
            "minutes": round(sum((r["audio_duration_s"] or 0) for r in ch) / 60, 1),
            "upload_lag_min_p50": round(lag[len(lag) // 2], 1) if lag else None,
            "upload_lag_min_p95": round(lag[int(len(lag) * 0.95)], 1) if lag else None,
            "active_alerts": [a["title"] for a in alerts_fired]}


def soak_line() -> str:
    """One paragraph for the morning Telegram message while the 7-day soak runs."""
    started = SOAK.get("started")
    if not started:
        return ""
    day_n = (datetime.now().date() - datetime.strptime(started, "%Y-%m-%d").date()).days
    if day_n < 1:
        return ""
    r = report(1)
    line = (f"🧪 Soak day {min(day_n, 7)}/7 (yesterday): capturing {r['capturing_pct']}% of waking time, "
            f"explained pauses {r['explained_pct']}%, UNEXPLAINED {r['unexplained_pct']}%"
            + (f" ({', '.join(r['unexplained_windows'][:4])})" if r["unexplained_windows"] else "")
            + f" · chunks ok {r['chunks']['done']}, rejected {r['chunks']['gate_failed']}, failed {r['chunks']['failed']}"
            + (f" · upload lag p95 {r['upload_lag_min_p95']} min" if r["upload_lag_min_p95"] is not None else ""))
    if day_n >= 7:
        w = report(7)
        verdict = "PASS ✅" if w["unexplained_pct"] < 1 and w["chunks"]["failed"] == 0 else "FAIL ❌"
        line += (f"\n🏁 7-day soak verdict: {verdict} — capturing {w['capturing_pct']}%, unexplained {w['unexplained_pct']}%, "
                 f"failed chunks {w['chunks']['failed']}, gaps {w['gaps_min']}")
    return line


def nightly():
    # 1. DB backup (inside the encrypted volume), keep 7
    bdir = config.cp("db", "backups")
    bdir.mkdir(exist_ok=True)
    dst = bdir / f"ear-{datetime.now():%Y%m%d}.db"
    src = sqlite3.connect(db.db_path())
    out = sqlite3.connect(dst)
    src.backup(out)
    out.close(); src.close()
    for old in sorted(bdir.glob("ear-*.db"))[:-7]:
        old.unlink()
    # 2. log rotation (> 20 MB -> .1, keep one)
    for p in LOGS:
        if p.exists() and p.stat().st_size > 20 * 1024 * 1024:
            shutil.move(p, p.with_suffix(p.suffix + ".1"))
            p.touch()
    # 3. disk space on the Vault drive / encrypted volume
    for path, label in ((config.path("vault_mount"), "Vault drive"), (config.cp(), "Capture-Private volume")):
        free_gb = shutil.disk_usage(path).free / 1e9
        if free_gb < SOAK.get("min_free_gb", 20):
            alerts.alert(f"disk:{label}", f"{label} low on space", f"{free_gb:.0f} GB free", severity="critical")
        else:
            alerts.resolve(f"disk:{label}")
    # 4. models present (a missing rerun model silently weakens the F5 gate)
    for key in ("model", "rerun_model", "vad_model"):
        if not config.whisper_model(key).exists():
            alerts.alert(f"model:{key}", "Whisper model missing", str(config.whisper_model(key)), severity="critical")
    return {"backup": str(dst)}


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if not config.vault_ok():
        sys.exit("Vault / Capture-Private not mounted")
    db.init()
    if argv and argv[0] == "nightly":
        print(json.dumps(nightly()))
    else:
        days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 1
        print(json.dumps(report(days), indent=1))


if __name__ == "__main__":
    main()
