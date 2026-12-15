"""No silent failures: Telegram (via the router's bot credentials) + macOS notification + log.

Alerts are keyed so a persisting condition re-alerts at most every `realert_minutes`,
and a `resolve()` sends a single all-clear when it goes away.
"""
from __future__ import annotations
import json, os, subprocess, sys, time, urllib.request
from pathlib import Path
from . import config

def _env_file() -> Path:
    # Which .env holds TELEGRAM_BOT_TOKEN / TELEGRAM_ALLOWED_CHAT (default: the router's, one owner).
    return Path(os.path.expanduser(config.cfg().get("alerts", {}).get("telegram_env", "~/ai/router/.env")))
LOG = Path(os.path.expanduser("~/ai/autostart/logs/aios-ear.log"))
# Alert state lives outside Capture-Private so "volume unmounted" can itself be alerted/deduped.
STATE = Path(os.path.expanduser("~/ai/autostart/logs/aios-ear-alerts.json"))


def _env() -> dict:
    env = {}
    try:
        for line in _env_file().read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return env


def log(level: str, msg: str, **fields):
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "level": level, "msg": msg, **fields}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(json.dumps(rec, ensure_ascii=False), file=sys.stderr, flush=True)


def telegram(text: str) -> bool:
    if os.environ.get("EAR_NO_TELEGRAM"):
        log("INFO", "telegram suppressed (EAR_NO_TELEGRAM)", text=text)
        return False
    env = _env()
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat = env.get("TELEGRAM_ALLOWED_CHAT", "").split(",")[0].strip()
    if not token or not chat:
        log("ERROR", f"telegram not configured in {_env_file()}", text=text)
        return False
    try:
        data = json.dumps({"chat_id": chat, "text": text[:4000]}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                     data=data, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=15).read()
        return True
    except Exception as e:
        log("ERROR", "telegram send failed", err=str(e))
        return False


def _tg_upload(method: str, field: str, filename: str, data: bytes, caption: str, mime: str) -> bool:
    env = _env()
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat = env.get("TELEGRAM_ALLOWED_CHAT", "").split(",")[0].strip()
    if not token or not chat:
        return False
    import uuid
    b = uuid.uuid4().hex
    body = b"".join([
        f"--{b}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat}\r\n".encode(),
        f"--{b}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption[:1000]}\r\n".encode(),
        f"--{b}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode(),
        data, f"\r\n--{b}--\r\n".encode()])
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=body,
                               headers={"Content-Type": f"multipart/form-data; boundary={b}"}), timeout=300).read()
        return True
    except Exception as e:
        log("ERROR", f"telegram {method} failed", err=str(e))
        return False


def telegram_photo(png: bytes, caption: str = "") -> bool:
    return _tg_upload("sendPhoto", "photo", "image.png", png, caption, "image/png")


def telegram_document(data: bytes, filename: str, caption: str = "") -> bool:
    return _tg_upload("sendDocument", "document", filename, data, caption, "application/octet-stream")


def _mac_notify(title: str, msg: str):
    try:
        subprocess.run(["osascript", "-e",
                        f'display notification {json.dumps(msg[:180])} with title {json.dumps("AIOS Ear: " + title[:50])}'],
                       check=False, timeout=5, capture_output=True)
    except Exception:
        pass


def _load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def _save_state(s: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    os.replace(tmp, STATE)


def alert(key: str, title: str, body: str, severity: str = "warn", force: bool = False) -> bool:
    """Send an alert unless the same key alerted recently. While a problem stays open the reminders back off:
    realert_minutes, then x2, x4 ... capped at 12 h (2026-10-04: a 35 h phone outage sent 14 identical hourly
    messages). Returns True if sent."""
    base = config.cfg()["watchdog"]["realert_minutes"] * 60
    st = _load_state()
    prev = st.get(key)
    now = time.time()
    n = (prev or {}).get("n", 0) if (prev or {}).get("active") else 0
    if prev and prev.get("active") and now - prev["ts"] < min(base * 2 ** max(0, n - 1), 12 * 3600) and not force:
        return False
    icon = {"info": "ℹ️", "warn": "⚠️", "critical": "🔴"}.get(severity, "⚠️")
    sent = telegram(f"{icon} [AIOS Ear] {title}\n{body}")
    _mac_notify(title, body)
    log("ALERT", title, key=key, body=body, severity=severity, telegram=sent)
    st[key] = {"ts": now, "active": True, "title": title, "n": n + 1}
    _save_state(st)
    return True


def resolve(key: str, message: str | None = None):
    st = _load_state()
    prev = st.get(key)
    if prev and prev.get("active"):
        prev["active"] = False
        _save_state(st)
        if message:
            telegram(f"✅ [AIOS Ear] Resolved: {message}")
            log("RESOLVED", message, key=key)


def active_alerts() -> list[dict]:
    return [{"key": k, **v} for k, v in _load_state().items() if v.get("active")]
