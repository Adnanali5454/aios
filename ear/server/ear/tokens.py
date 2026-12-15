"""Per-device bearer tokens (F9). Only the sha256 of a token is stored; revocation is immediate."""
from __future__ import annotations
import hashlib, hmac, secrets, time
from . import config, db


def _h(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


def create(device_id: str, label: str = "", kind: str = "phone") -> str:
    tok = "ear_" + secrets.token_urlsafe(32)
    db.init()
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO devices(device_id, token_sha256, label, created_at, revoked_at, kind)"
                  " VALUES (?,?,?,?,NULL,?)", (device_id, _h(tok), label, time.time(), kind))
    return tok


def revoke(device_id: str) -> bool:
    with db.conn() as c:
        return c.execute("UPDATE devices SET revoked_at=? WHERE device_id=?", (time.time(), device_id)).rowcount > 0


_cache: dict[str, str] = {}   # last known-good tokens, so heartbeats still auth while the volume is unmounted


def verify(tok: str) -> str | None:
    th = _h(tok)
    if not config.vault_ok():
        return _cache.get(th)
    with db.conn() as c:
        rows = c.execute("SELECT device_id, token_sha256 FROM devices WHERE revoked_at IS NULL").fetchall()
    _cache.clear()
    _cache.update({r["token_sha256"]: r["device_id"] for r in rows})
    for h, dev in _cache.items():
        if hmac.compare_digest(h, th):
            return dev
    return None
