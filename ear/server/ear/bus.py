"""NATS publish on the existing AIOS spine, using its canonical Event envelope.

Subjects: aios.capture.android.{ambient|call|test}. They live in a dedicated JetStream
stream (AIOS_CAPTURE) so the existing AIOS stream config is untouched and nothing
about the running bus needs a restart.
"""
from __future__ import annotations
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))   # server/aios/envelope.py
from aios.envelope import Event  # noqa: E402
import nats  # noqa: E402
from nats.js.api import StreamConfig, RetentionPolicy  # noqa: E402

NATS_URL = "nats://127.0.0.1:4222"
STREAM = "AIOS_CAPTURE"
SUBJECTS = ["aios.capture.>"]
_nc = None
_js = None


async def js():
    global _nc, _js
    if _nc is None or _nc.is_closed or not _nc.is_connected:
        _nc = await nats.connect(NATS_URL, name="aios-ear", max_reconnect_attempts=-1)
        _js = _nc.jetstream()
        cfg = StreamConfig(name=STREAM, subjects=SUBJECTS, retention=RetentionPolicy.LIMITS,
                           max_age=30 * 24 * 3600, duplicate_window=120)
        try:
            await _js.add_stream(cfg)
        except Exception:
            await _js.update_stream(cfg)
    return _js


async def publish_chunk(chunk: dict):
    source = chunk["source"] if chunk["source"] in ("ambient", "call") else "test"
    subj = f"aios.capture.android.{source}"
    ev = Event(source=f"ear.{chunk['device_id']}", type=f"capture.android.{source}",
               subject=subj, sensitivity="secret",
               payload={"chunk_id": chunk["id"], "sha256": chunk["sha256"],
                        "source": chunk["source"], "device_id": chunk["device_id"],
                        "start_ts": chunk.get("start_ts"), "end_ts": chunk.get("end_ts"),
                        "priority": chunk["priority"]})
    ev.validate()
    j = await js()
    return await j.publish(subj, ev.to_json(), headers={"Nats-Msg-Id": chunk["sha256"]})


async def publish_status(kind: str, payload: dict):
    """Lifecycle events (transcribed / gate_failed / deleted) -> aios.capture.ear.<kind>."""
    ev = Event(source="ear.worker", type=f"capture.ear.{kind}", subject=f"aios.capture.ear.{kind}",
               sensitivity="internal", payload=payload)
    j = await js()
    return await j.publish(ev.subject, ev.to_json(), headers={"Nats-Msg-Id": ev.content_hash})
