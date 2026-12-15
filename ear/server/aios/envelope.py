"""The AIOS event envelope: one JSON shape for everything published on the NATS bus.

Every service (capture, agents, scheduler) publishes `Event`s, so a consumer can route, deduplicate and audit
without knowing who produced the message.
"""
from __future__ import annotations
import hashlib, json, time, uuid
from dataclasses import asdict, dataclass, field

SENSITIVITY = ("public", "internal", "secret")


@dataclass
class Event:
    source: str            # who produced it, e.g. "ear.phone"
    type: str              # what happened, e.g. "capture.android.ambient"
    subject: str           # the NATS subject it is published on
    payload: dict
    sensitivity: str = "internal"   # secret = never leaves the machine, never shown to cloud models
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ts: float = field(default_factory=time.time)
    version: int = 1

    def validate(self) -> None:
        if self.sensitivity not in SENSITIVITY:
            raise ValueError(f"sensitivity must be one of {SENSITIVITY}")
        for k in ("source", "type", "subject"):
            if not getattr(self, k):
                raise ValueError(f"{k} is required")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be a dict")

    @property
    def content_hash(self) -> str:
        """Stable across retries: same type, subject and payload -> same hash (used as the NATS dedupe id)."""
        body = json.dumps({"type": self.type, "subject": self.subject, "payload": self.payload}, sort_keys=True, default=str)
        return hashlib.sha256(body.encode()).hexdigest()

    def to_json(self) -> bytes:
        return json.dumps(asdict(self), default=str).encode()
