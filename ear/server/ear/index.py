"""Capture index (SQLite FTS5 in Capture-Private). Distilled fields only — summaries, people,
topics, commitments. Queried only by loopback callers (the Router's local-only path)."""
from __future__ import annotations
import time
from . import db
from .brain import resolve_deadline


def _party(chunk: dict):
    """Only a phone call's counterparty is a person; a meeting's is the app (e.g. com.brave.Browser.helper)."""
    return chunk.get("counterparty") if chunk.get("source") == "call" else None


def add(chunk: dict, ex: dict, day: str):
    with db.conn() as c:
        c.execute("DELETE FROM capture_fts WHERE chunk_id=?", (chunk["id"],))
        c.execute("INSERT INTO capture_fts(chunk_id, day, source, counterparty, category, summary, people, topics)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  (chunk["id"], day, chunk["source"], chunk.get("counterparty") or "", ex.get("category", ""),
                   ex.get("summary", ""), ", ".join(ex.get("people", [])), ", ".join(ex.get("topics", []))))
        c.execute("DELETE FROM commitments WHERE chunk_id=? AND done=0", (chunk["id"],))   # keep ticked-off items
        for it in ex.get("commitments_by_me", []):
            c.execute("INSERT INTO commitments(chunk_id, day, direction, task, counterparty, deadline, confidence, source_quote, due_date)"
                      " VALUES (?,?,?,?,?,?,?,?,?)", (chunk["id"], day, "by_me", it["task"],
                                                       it.get("owed_to") or _party(chunk), it.get("deadline"),
                                                       it.get("confidence"), it.get("source_quote"), resolve_deadline(it.get("deadline"), day)))
        for it in ex.get("commitments_owed_to_me", []):
            c.execute("INSERT INTO commitments(chunk_id, day, direction, task, counterparty, deadline, confidence, source_quote, due_date)"
                      " VALUES (?,?,?,?,?,?,?,?,?)", (chunk["id"], day, "owed_to_me", it["task"],
                                                       it.get("owed_by") or _party(chunk), it.get("deadline"),
                                                       it.get("confidence"), it.get("source_quote"), resolve_deadline(it.get("deadline"), day)))


def search(q: str = "", counterparty: str = "", days: int = 30) -> dict:
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    with db.conn() as c:
        hits = []
        if q:
            fts_q = " OR ".join(f'"{w}"' for w in q.replace('"', " ").split() if len(w) > 2) or '""'
            hits = [dict(r) for r in c.execute(
                "SELECT chunk_id, day, source, counterparty, category, summary, people, topics FROM capture_fts "
                "WHERE capture_fts MATCH ? AND day >= ? ORDER BY rank LIMIT 20", (fts_q, since))]
        cq = "SELECT * FROM commitments WHERE day >= ?"
        args: list = [since]
        if counterparty:
            cq += " AND counterparty LIKE ?"
            args.append(f"%{counterparty}%")
        elif q:
            cq += " AND (task LIKE ? OR counterparty LIKE ?)"
            args += [f"%{q}%", f"%{q}%"]
        cq += " ORDER BY day DESC LIMIT 50"
        commits = [dict(r) for r in c.execute(cq, args)]
    return {"query": q, "counterparty": counterparty, "since": since, "hits": hits, "commitments": commits}


def add_commitments(chunk_id: str, day: str, com: dict):
    """Conversation-level commitments (key = 'session:<first chunk id>')."""
    with db.conn() as c:
        c.execute("DELETE FROM commitments WHERE chunk_id=? AND done=0", (chunk_id,))   # keep ticked-off items
        for key, direction, party in (("commitments_by_me", "by_me", "owed_to"), ("commitments_owed_to_me", "owed_to_me", "owed_by")):
            for it in com.get(key, []):
                c.execute("INSERT INTO commitments(chunk_id, day, direction, task, counterparty, deadline, confidence, source_quote, due_date)"
                          " VALUES (?,?,?,?,?,?,?,?,?)", (chunk_id, day, direction, it["task"], it.get(party), it.get("deadline"),
                                                           it.get("confidence"), it.get("source_quote"), resolve_deadline(it.get("deadline"), day)))
