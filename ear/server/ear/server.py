"""AIOS Ear ingest server.

  POST /ear/v1/ingest      multipart chunk upload  -> 202 {id, sha256_ok}   (bearer token per device)
  POST /ear/v1/heartbeat   phone state every 5 min (F2 dead-man switch)
  POST /ear/v1/gaps        explainable gaps: private mode, silenced mic, internet calls, in-call
  GET  /ear/v1/ledger      sha256s the server holds for this device (phone reconciles -> zero loss)
  GET  /ear/v1/status      aggregate numbers for Mission Control (no content)
  GET  /ear/v1/query       capture index search — LOOPBACK ONLY (Router local path, no web tools)

Served on 127.0.0.1 (behind `tailscale serve` HTTPS, tailnet only) and on the tailnet IP (F10 fallback).
The same routes are also mounted without the /ear prefix because `tailscale serve --set-path /ear` strips it.
"""
from __future__ import annotations
import asyncio, hashlib, json, os, re, shutil, threading, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import alerts, bus, config, db, tokens

C = config.cfg()
TZ = ZoneInfo(C["watchdog"]["timezone"])
PRIORITY = {"call": 0, "meeting": 0, "test": 1, "ambient": 5}
AUDIO_EXT = {".m4a", ".aac", ".mp4", ".3gp", ".amr", ".ogg", ".opus", ".wav", ".mp3", ".webm", ".flac", ".enc"}

app = FastAPI(title="AIOS Ear")
app.add_middleware(CORSMiddleware, allow_origin_regex=r"^https?://(owner-home-server[^/]*|100\.82\.145\.37|127\.0\.0\.1|localhost)(:\d+)?$",
                   allow_methods=["GET"], allow_headers=["*"])
api = APIRouter()
ACCESS_LOG = Path(os.path.expanduser("~/ai/autostart/logs/aios-ear-access.log"))


@app.middleware("http")
async def _access_log(request: Request, call_next):
    """Every device request (not Mission Control polling) -> one line, so phone connectivity is diagnosable."""
    t0 = time.time()
    resp = await call_next(request)
    path = request.url.path
    if not path.endswith(("/status", "/health")):
        ip = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")
        with open(ACCESS_LOG, "a") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {ip} {request.method} {path} {resp.status_code} {int((time.time()-t0)*1000)}ms\n")
    return resp


def _unavailable(what: str):
    alerts.alert("vault_unmounted", "Vault / Capture-Private not mounted",
                 f"Ingest is refusing uploads (503) until the volume is back. Phone keeps its queue. ({what})",
                 severity="critical")
    return JSONResponse({"error": "storage unavailable", "retry": True}, status_code=503)


def _auth(authorization: str | None) -> str | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return tokens.verify(authorization.split(" ", 1)[1].strip())


def _loopback(request: Request) -> bool:
    """True only for genuinely local callers. `tailscale serve` also connects from 127.0.0.1, but it
    adds X-Forwarded-For / Tailscale-* headers — any proxied request is treated as remote."""
    if any(h.lower().startswith(("x-forwarded", "tailscale-", "forwarded")) for h in request.headers.keys()):
        return False
    return (request.client.host if request.client else "") in ("127.0.0.1", "::1")


def _epoch(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=TZ)
        return d.timestamp()
    except ValueError:
        try:
            v = float(ts)
            return v / 1000.0 if v > 1e11 else v
        except ValueError:
            return None


# ------------------------------------------------------------------ ingest
@api.post("/v1/ingest", status_code=202)
async def ingest(request: Request,
                 audio_chunk: UploadFile = File(...),
                 device_id: str = Form(...),
                 source: str = Form(...),
                 start_ts: str = Form(...),
                 end_ts: str = Form(...),
                 sha256: str = Form(...),
                 counterparty: str | None = Form(None),
                 direction: str | None = Form(None),
                 sim: str | None = Form(None),
                 media_playing: str | None = Form(None),
                 meta: str | None = Form(None),
                 authorization: str | None = Header(None)):
    if not config.vault_ok():
        return _unavailable("ingest")
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    if dev != device_id:
        return JSONResponse({"error": "token not valid for this device_id"}, status_code=403)
    if source not in PRIORITY:
        return JSONResponse({"error": "source must be ambient|call|meeting|test"}, status_code=400)
    if not config.vault_ok():
        return _unavailable("ingest")
    alerts.resolve("vault_unmounted", "Vault / Capture-Private mounted again; ingest accepting uploads.")
    sha256 = sha256.lower().strip()

    with db.conn() as c:
        row = c.execute("SELECT id FROM chunks WHERE sha256=?", (sha256,)).fetchone()
    if row:   # idempotent retry: phone didn't see our first 202
        return JSONResponse({"id": row["id"], "sha256_ok": True, "duplicate": True}, status_code=202)

    ext = Path(audio_chunk.filename or "").suffix.lower()
    ext = ext if ext in AUDIO_EXT else ".m4a"
    cid = db.new_id()
    inbox = config.cp("inbox")
    part = inbox / f".{cid}.part"
    h = hashlib.sha256()
    size = 0
    max_bytes = C["server"]["max_upload_mb"] * 1024 * 1024
    try:
        with open(part, "wb") as out:
            while chunk := await audio_chunk.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError("too large")
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except ValueError:
        part.unlink(missing_ok=True)
        return JSONResponse({"error": "upload too large"}, status_code=413)
    except OSError as e:
        part.unlink(missing_ok=True)
        if not config.vault_ok():
            return _unavailable(str(e))
        raise
    got = h.hexdigest()
    if got != sha256:
        part.unlink(missing_ok=True)
        db.event("warn", "sha_mismatch", f"device={device_id} claimed={sha256} got={got} bytes={size}")
        return JSONResponse({"id": None, "sha256_ok": False, "error": "sha256 mismatch"}, status_code=422)

    dest = inbox / f"{cid}{ext}"
    os.replace(part, dest)
    s_ep, e_ep = _epoch(start_ts), _epoch(end_ts)
    rec = dict(id=cid, sha256=sha256, device_id=device_id, source=source, start_ts=start_ts, end_ts=end_ts,
               start_epoch=s_ep, end_epoch=e_ep, counterparty=counterparty, direction=direction, sim=sim,
               media_playing=1 if (media_playing or "").lower() in ("1", "true", "yes") else 0,
               meta_json=meta, orig_filename=audio_chunk.filename, bytes=size, received_at=time.time(),
               priority=PRIORITY[source], status="received", audio_path=str(dest), audio_state="inbox")
    cols = ",".join(rec)
    with db.conn() as c:
        c.execute(f"INSERT INTO chunks({cols}) VALUES ({','.join('?' * len(rec))})", tuple(rec.values()))
    db.event("info", "received", f"{source} {size}B from {device_id}", cid)
    try:
        await bus.publish_chunk(rec)
    except Exception as e:  # bytes are safe on disk; worker also polls the ledger
        db.event("warn", "nats_publish_failed", str(e), cid)
        alerts.log("WARN", "nats publish failed", chunk=cid, err=str(e))
    return JSONResponse({"id": cid, "sha256_ok": True}, status_code=202)


# ------------------------------------------------------------------ heartbeat / gaps / ledger
@api.post("/v1/heartbeat")
async def heartbeat(request: Request, authorization: str | None = Header(None)):
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    b = await request.json()
    hb = dict(device_id=dev, received_at=time.time(), phone_ts=b.get("ts"), state=b.get("state"),
              queue_depth=b.get("queue_depth"), queue_bytes=b.get("queue_bytes"),
              oldest_pending_epoch=b.get("oldest_pending_epoch"), last_upload_epoch=b.get("last_upload_epoch"),
              battery=b.get("battery"), charging=1 if b.get("charging") else 0,
              minutes_today=b.get("minutes_today"), app_version=b.get("app_version"),
              last_error=b.get("last_error"), extra_json=db.dumps(b.get("extra") or {}))
    LAST_HB[dev] = hb
    if config.vault_ok():
        with db.conn() as c:
            c.execute(f"INSERT INTO heartbeats({','.join(hb)}) VALUES ({','.join('?' * len(hb))})",
                      tuple(hb.values()))
    alerts.resolve(f"hb_stale:{dev}", f"{dev} heartbeat is back (state={hb['state']}).")
    return {"ok": True, "server_time": time.time(), "vault_ok": config.vault_ok(),
            "mac_capture_enabled": bool(config.cfg().get("mac", {}).get("capture_enabled", True)) and _mac_version_ok(hb.get("app_version"))
                                   and dev not in (config.cfg().get("mac", {}).get("screen_only_devices") or [])}


def _mac_version_ok(v: str | None) -> bool:
    """An older Mac app left running next to a newer one records every meeting twice (2026-09-25: 1.2.0 + 1.3.0)."""
    if not v or not str(v).startswith("mac-"):
        return True
    def t(x):
        return tuple(int(p) for p in str(x).replace("mac-", "").split(".") if p.isdigit())
    return t(v) >= t(config.cfg().get("mac", {}).get("min_version", "0"))


@api.post("/v1/gaps")
async def gaps(request: Request, authorization: str | None = Header(None)):
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    if not config.vault_ok():
        return _unavailable("gaps")
    items = await request.json()
    items = items if isinstance(items, list) else [items]
    n = 0
    with db.conn() as c:
        for g in items:
            cur = c.execute("INSERT OR IGNORE INTO gaps(device_id,start_ts,end_ts,start_epoch,end_epoch,reason,detail,received_at)"
                            " VALUES (?,?,?,?,?,?,?,?)",
                            (dev, g.get("start_ts"), g.get("end_ts"), _epoch(g.get("start_ts")), _epoch(g.get("end_ts")),
                             g.get("reason", "unknown"), g.get("detail"), time.time()))
            n += cur.rowcount
    return {"ok": True, "stored": n}


@api.post("/v1/activity")
async def activity_ingest(request: Request, authorization: str | None = Header(None)):
    """Mac app: frontmost app + window title spans (never screenshots or content)."""
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    if not config.vault_ok():
        return _unavailable("activity")
    from . import activity
    b = await request.json()
    return {"ok": True, "stored": activity.ingest(dev, b.get("items", []))}


@api.post("/v1/screen")
async def screen_ingest(request: Request, authorization: str | None = Header(None)):
    """Mac app screen memory: one frame per active minute (JPEG + on-device OCR text + app/title/url)."""
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    if not config.vault_ok():
        return _unavailable("screen")
    from . import screens
    form = await request.form()
    try:
        meta = json.loads(form.get("meta") or "{}")
    except Exception:
        return JSONResponse({"error": "bad meta"}, status_code=400)
    img = form.get("image")
    data = await img.read() if img is not None and hasattr(img, "read") else None
    if data and len(data) > 3_000_000:
        return JSONResponse({"error": "image too large"}, status_code=413)
    return {"ok": True, **screens.ingest(dev, meta, data)}


@api.post("/v1/screentime")
async def screentime_ingest(request: Request, authorization: str | None = Header(None)):
    """Mac app with Full Disk Access: raw Biome files (App.InFocus remote streams + sync.db) -> iPhone lane."""
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    if not config.vault_ok():
        return _unavailable("screentime")
    from . import screentime
    form = await request.form()
    rel = str(form.get("path") or "")
    f = form.get("file")
    if not rel or f is None or not hasattr(f, "read"):
        return JSONResponse({"error": "path and file required"}, status_code=400)
    data = await f.read()
    if len(data) > 20_000_000:
        return JSONResponse({"error": "too large"}, status_code=413)
    screentime.store(dev, rel, data)
    n = await asyncio.to_thread(screentime.rebuild, dev) if form.get("last") == "1" else None
    return {"ok": True, "spans": n}


@api.post("/v1/calendar")
async def calendar_ingest(request: Request, authorization: str | None = Header(None)):
    """Mac app: upcoming calendar events (EventKit) for pre-meeting briefs."""
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    if not config.vault_ok():
        return _unavailable("calendar")
    from . import nudge
    b = await request.json()
    nudge.store_events(dev, b.get("events", []))
    return {"ok": True, "stored": len(b.get("events", []))}


@api.post("/v1/crash")
async def crash_report(request: Request, authorization: str | None = Header(None)):
    """Mac app crash reports (macOS .ips) -> Capture-Private/crash/, plus an alert with the crashing frame."""
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    b = await request.json()
    name = re.sub(r"[^\w.\-]", "_", b.get("name", "crash.ips"))[:120]
    d = config.cp("crash")
    d.mkdir(exist_ok=True)
    (d / f"{dev}-{name}").write_text(b.get("report", ""), encoding="utf-8")
    alerts.alert(f"crash:{dev}", f"{dev} app crashed", f"Crash report received: {name} (Capture-Private/crash/)")
    return {"ok": True}


@api.get("/v1/ledger")
async def ledger(since_epoch: float = 0, authorization: str | None = Header(None)):
    dev = _auth(authorization)
    if not dev:
        return JSONResponse({"error": "bad token"}, status_code=401)
    if not config.vault_ok():
        return _unavailable("ledger")
    with db.conn() as c:
        rows = c.execute("SELECT sha256, id, status FROM chunks WHERE device_id=? AND received_at>=?",
                         (dev, since_epoch)).fetchall()
    return {"device_id": dev, "count": len(rows), "items": [dict(r) for r in rows]}


# ------------------------------------------------------------------ status (Mission Control)
def _day_bounds(day: datetime | None = None):
    d = (day or datetime.now(TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.timestamp(), d.timestamp() + 86400


def status_snapshot() -> dict:
    s = {"vault_ok": config.vault_ok(), "ts": time.time(), "alerts": alerts.active_alerts(),
         "worker_alive": _worker_alive()}
    if not s["vault_ok"]:
        return s
    a, b = _day_bounds()
    with db.conn() as c:
        s["minutes_today"] = round((c.execute(
            "SELECT COALESCE(SUM(audio_duration_s),0) FROM chunks WHERE received_at>=? AND received_at<?",
            (a, b)).fetchone()[0] or 0) / 60, 1)
        s["by_source_today"] = {r[0]: round((r[1] or 0) / 60, 1) for r in c.execute(
            "SELECT source, SUM(audio_duration_s) FROM chunks WHERE received_at>=? GROUP BY source", (a,))}
        s["chunks_today"] = c.execute("SELECT COUNT(*) FROM chunks WHERE received_at>=?", (a,)).fetchone()[0]
        s["queue_depth"] = c.execute(
            "SELECT COUNT(*) FROM chunks WHERE status IN ('received','transcribing','transcribed','extracting')").fetchone()[0]
        s["failures_24h"] = c.execute(
            "SELECT COUNT(*) FROM chunks WHERE status IN ('failed','gate_failed') AND updated_at>=?",
            (time.time() - 86400,)).fetchone()[0]
        s["last_sync"] = c.execute("SELECT MAX(received_at) FROM chunks").fetchone()[0]
        s["quarantined"] = c.execute("SELECT COUNT(*) FROM chunks WHERE audio_state='quarantine'").fetchone()[0]
        s["by_category_today"] = {r[0]: round((r[1] or 0) / 60, 1) for r in c.execute(
            "SELECT COALESCE(category, CASE WHEN status IN ('gate_failed','failed') THEN 'rejected (gate)' WHEN status='no_speech' THEN 'no speech' ELSE 'pending' END) AS cat,"
            " SUM(audio_duration_s) FROM chunks WHERE received_at>=? GROUP BY cat", (a,))}
        # the PHONE's heartbeat (until 2026-09-29 this took the newest heartbeat of any device, so the Mac's
        # "mac-1.5.0, battery null" was reported as the phone)
        hb = c.execute("SELECT h.* FROM heartbeats h JOIN devices d ON d.device_id = h.device_id WHERE d.kind='phone' "
                       "AND d.revoked_at IS NULL ORDER BY h.received_at DESC LIMIT 1").fetchone()
        s["last_heartbeat"] = dict(hb) if hb else None
        s["device_heartbeats"] = [dict(r) for r in c.execute(
            "SELECT h.device_id, d.kind, h.state, h.app_version, h.battery, MAX(h.received_at) AS received_at FROM heartbeats h "
            "JOIN devices d ON d.device_id = h.device_id WHERE d.revoked_at IS NULL AND d.kind IN ('phone','desktop') "
            "GROUP BY h.device_id")]
        s["recent_errors"] = [dict(r) for r in c.execute(
            "SELECT ts, kind, chunk_id, message FROM events WHERE level IN ('error','warn') ORDER BY ts DESC LIMIT 8")]
        s["gaps_today_min"] = round((c.execute(
            "SELECT COALESCE(SUM(end_epoch-start_epoch),0) FROM gaps WHERE start_epoch>=?", (a,)).fetchone()[0] or 0) / 60, 1)
    return s


@api.get("/v1/status")
async def status():
    return status_snapshot()


@api.get("/v1/query")
async def query(request: Request, q: str = "", counterparty: str = "", days: int = 30):
    """Capture index: summaries/commitments only. Refuses anything but loopback."""
    if not _loopback(request):
        return JSONResponse({"error": "loopback only"}, status_code=403)
    if not config.vault_ok():
        return _unavailable("query")
    from . import index
    return index.search(q=q, counterparty=counterparty, days=days)


@api.get("/v1/ask")
async def ask_local(request: Request, q: str = ""):
    """Router intents (commitments / meetings / people): Ear's own local assistant, summary level (no raw transcripts,
    no screens), local model only. Loopback only: the Router runs on this Mac."""
    if not _loopback(request):
        return JSONResponse({"error": "loopback only"}, status_code=403)
    if not config.vault_ok():
        return _unavailable("ask")
    import asyncio
    from . import agent
    r = await asyncio.to_thread(agent.ask, q[:1000], [], False)
    return {"answer": r.get("answer"), "sources": r.get("sources", [])[:12]}


@api.get("/v1/kpi")
async def kpi(request: Request):
    """Aggregate numbers only (Mission Control card + KPI strip). Loopback only."""
    if not _loopback(request):
        return JSONResponse({"error": "loopback only"}, status_code=403)
    import asyncio
    from . import kpis
    return await asyncio.to_thread(kpis.snapshot)


@api.get("/v1/health")
async def health():
    return {"ok": True, "vault_ok": config.vault_ok()}


from . import app_api  # noqa: E402
from fastapi.responses import FileResponse, RedirectResponse  # noqa: E402
STATIC = Path(__file__).parent / "static"
for r in (api, app_api.router):
    app.include_router(r, prefix="/ear")
    app.include_router(r)   # tailscale serve --set-path /ear strips the prefix


@app.get("/ear/app/{rest:path}", include_in_schema=False)
@app.get("/app/{rest:path}", include_in_schema=False)
async def app_page(rest: str = ""):
    """The AIOS Ear app (single page). Data needs a device token; the page itself holds no data."""
    f = STATIC / (rest if rest and (STATIC / rest).is_file() else "index.html")
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


@app.get("/v1/app/ui-version", include_in_schema=False)
@app.get("/ear/v1/app/ui-version", include_in_schema=False)
async def ui_version():
    """Open app windows poll this and reload themselves when the page changes (no data, no auth needed)."""
    return {"v": int((STATIC / "index.html").stat().st_mtime)}


@app.get("/ear/app", include_in_schema=False)
@app.get("/app", include_in_schema=False)
async def app_redirect():
    return RedirectResponse("app/")


# ------------------------------------------------------------------ dead-man watchdog (F2/F6/F11/F16)
LAST_HB: dict[str, dict] = {}
WORKER_BEAT = Path(os.path.expanduser("~/ai/autostart/logs/aios-ear-worker.beat"))


GUARDIAN_STATE = Path(os.path.expanduser("~/ai/autostart/logs/aios-ear-guardian.state.json"))


def _worker_alive() -> bool:
    try:
        return time.time() - WORKER_BEAT.stat().st_mtime < 600
    except FileNotFoundError:
        return False


def _waking(now: datetime) -> bool:
    a, b = C["watchdog"]["waking_hours"]
    hm = now.strftime("%H:%M")
    return a <= hm <= b


def watchdog_tick():
    w = C["watchdog"]
    now = time.time()
    nowl = datetime.now(TZ)
    if not config.vault_ok():
        _unavailable("watchdog")
        return
    alerts.resolve("vault_unmounted", "Vault / Capture-Private mounted again.")
    with db.conn() as c:
        kinds = {r[0]: (r[1] or "phone") for r in c.execute("SELECT device_id, kind FROM devices WHERE revoked_at IS NULL")}
        for dev, kind in kinds.items():
            if kind in ("ui", "mcp"):                 # app windows and AI-tool keys (MCP) never send heartbeats
                continue                       # browser/app sign-in token, not a capture device
            if kind == "desktop":
                _watch_desktop(c, dev, now)
                continue
            hb = LAST_HB.get(dev)
            if not hb:
                r = c.execute("SELECT * FROM heartbeats WHERE device_id=? ORDER BY received_at DESC LIMIT 1",
                              (dev,)).fetchone()
                hb = dict(r) if r else None
            if not hb:
                created = c.execute("SELECT created_at FROM devices WHERE device_id=?", (dev,)).fetchone()[0]
                if now - created > 1800 and _waking(nowl):
                    alerts.alert(f"never_seen:{dev}", "Phone paired but never connected",
                                 f"{dev} was paired {(now - created) / 60:.0f} min ago but has sent no heartbeat. "
                                 "Check the token in the app (Test connection) and that Tailscale is on.")
                continue
            age = (now - hb["received_at"]) / 60
            if age > w["heartbeat_stale_minutes"] and _waking(nowl):
                alerts.alert(f"hb_stale:{dev}", "Phone heartbeat stopped",
                             f"No heartbeat from {dev} for {age:.0f} min. Last state: {hb.get('state')}. "
                             "The phone keeps recording and uploads later. Check that Tailscale is connected on the phone; if it is, open "
                             "AIOS Ear and tap Resume (the service may have been killed or the phone rebooted).",
                             severity="critical")
                continue
            # state != capturing for too long during waking hours
            since = c.execute("SELECT MAX(received_at) FROM heartbeats WHERE device_id=? AND state='capturing'",
                              (dev,)).fetchone()[0]
            not_cap_min = (now - since) / 60 if since else age
            key = f"not_capturing:{dev}"
            if hb.get("state") not in ("capturing", "in_call") and not_cap_min > w["not_capturing_minutes"] and _waking(nowl):
                alerts.alert(key, "Phone not capturing",
                             f"{dev} state is '{hb.get('state')}' for ~{not_cap_min:.0f} min. "
                             f"Last error: {hb.get('last_error') or '-'}")
            elif hb.get("state") in ("capturing", "in_call"):
                alerts.resolve(key, f"{dev} is capturing again.")
            # phone upload backlog (F11)
            op = hb.get("oldest_pending_epoch")
            key = f"phone_backlog:{dev}"
            if op and (now - op) / 3600 > w["phone_backlog_alert_hours"]:
                alerts.alert(key, "Phone upload backlog",
                             f"{dev} has {hb.get('queue_depth')} chunks ({(hb.get('queue_bytes') or 0) / 1e6:.0f} MB) "
                             f"waiting; oldest {(now - op) / 3600:.1f} h. Check Tailscale on the phone.")
            else:
                alerts.resolve(key)
        # transcription backlog (F16)
        oldest = c.execute("SELECT MIN(received_at) FROM chunks WHERE status IN ('received','transcribing')").fetchone()[0]
        if oldest and (now - oldest) / 3600 > C["scheduling"]["backlog_alert_hours"]:
            alerts.alert("transcribe_backlog", "Transcription backlog",
                         f"Oldest untranscribed chunk is {(now - oldest) / 3600:.1f} h old. GPU contention or worker stuck.")
        else:
            alerts.resolve("transcribe_backlog", "Transcription backlog cleared.")
    if not _worker_alive():
        alerts.alert("worker_dead", "Transcription worker not running",
                     "aios-ear-worker has not beaten in 10 min. launchd should restart it; check ~/ai/autostart/logs/aios-ear-worker.err.log",
                     severity="critical")
    else:
        alerts.resolve("worker_dead", "Transcription worker is running again.")
    # the guardian (bin/ear-guardian, every 60 s) watches this server; this watches the guardian
    try:
        g_age = time.time() - GUARDIAN_STATE.stat().st_mtime
    except FileNotFoundError:
        g_age = 1e9
    if g_age > 600:
        alerts.alert("guardian_dead", "AIOS Ear guardian not running",
                     "The self-healing guardian has not run for 10+ min, so hangs and reboots will not be auto-fixed. "
                     "launchctl kickstart gui/$(id -u)/dev.aios.aios-ear-guardian; log: ~/ai/autostart/logs/aios-ear-guardian.err.log",
                     severity="critical")
    else:
        alerts.resolve("guardian_dead", "AIOS Ear guardian is running again.")


def _watch_desktop(c, dev: str, now: float):
    """Laptop: idle between meetings and asleep at night are normal. Alert only on a long silence (the app is
    probably not running) or when it reports it can't capture meeting audio."""
    r = c.execute("SELECT * FROM heartbeats WHERE device_id=? ORDER BY received_at DESC LIMIT 1", (dev,)).fetchone()
    if not r:
        return
    hb = dict(r)
    if (now - hb["received_at"]) / 3600 > 72:
        alerts.alert(f"hb_stale:{dev}", "Mac capture app silent for 3 days",
                     f"No heartbeat from {dev} since {datetime.fromtimestamp(hb['received_at'], TZ):%d %b %H:%M}. "
                     "Is AIOS Ear running in the laptop menu bar?")
    else:
        alerts.resolve(f"hb_stale:{dev}")
    extra = json.loads(hb.get("extra_json") or "{}")
    if extra.get("screen_permission") is False:
        alerts.alert(f"perm:{dev}", "Mac app can't hear meetings",
                     "Grant AIOS Ear 'Screen & System Audio Recording' in System Settings → Privacy & Security, then restart it.")
    else:
        alerts.resolve(f"perm:{dev}")
    if hb.get("last_error") and "token" in (hb.get("last_error") or ""):
        alerts.alert(f"auth:{dev}", "Mac app token rejected", "Re-pair the laptop: ear-admin pair-mac")


def _watchdog_loop():
    time.sleep(30)
    while True:
        try:
            watchdog_tick()
        except Exception as e:
            alerts.log("ERROR", "watchdog tick failed", err=str(e))
        time.sleep(60)


@app.on_event("startup")
async def _startup():
    if config.vault_ok():
        db.init()
    else:
        alerts.log("ERROR", "startup: vault not mounted")
    threading.Thread(target=_watchdog_loop, daemon=True).start()
    try:
        await bus.js()
    except Exception as e:
        alerts.log("WARN", "NATS not reachable at startup", err=str(e))


def main():
    import uvicorn
    s = C["server"]
    cfgs = [uvicorn.Config(app, host=s["bind_loopback"], port=s["port"], log_level="info")]
    if s.get("bind_tailnet"):
        cfgs.append(uvicorn.Config(app, host=s["bind_tailnet"], port=s["port"], log_level="warning"))

    async def run_all():
        servers = [uvicorn.Server(c) for c in cfgs]
        for sv in servers[1:]:
            sv.config.lifespan = "off"
        await asyncio.gather(*(sv.serve() for sv in servers), return_exceptions=True)
    asyncio.run(run_all())


if __name__ == "__main__":
    main()
