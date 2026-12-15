"""Meeting recaps the user can forward as they are: after a meeting (or a real multi-person conversation), a short,
WhatsApp-ready message — what was decided, who does what by when (everyone's items, not only his), open questions.
Built from the conversation's chapters (every point is grounded in cited lines), its to-dos and other people's
action items. Stored on the conversation; sent to Telegram once when the meeting ends; "Copy" in the app.
"""
from __future__ import annotations
import json, time
from datetime import datetime
from . import alerts, db, llm
from .notes import TZ

RECAP_SYS = """Write the recap message the user will forward to the people in this meeting (WhatsApp/Teams chat). Plain text,
no markdown headings, English (names as given; keep Hindi terms people use). Structure:
*<short meeting title> — <day>*
Decided:
• ...
Action items:
• <Name> — <task> (by <deadline if one was said>)
Open questions:
• ...
Only what the material says; skip a section that would be empty; at most 7 action items, most important first;
never invent owners or dates; under 160 words. Output only the message."""


def eligible(conv: dict) -> bool:
    ppl = [p for p in json.loads(conv.get("speakers") or "[]") if p != "Me" and not p.startswith(("Speaker", "Room speaker", "Other"))]
    return (conv.get("words") or 0) >= 300 and conv.get("category") not in ("fragment", "media-background", "personal", "family") and \
        (conv.get("source") in ("meeting", "call") or len(ppl) >= 2)


def init():
    with db.conn() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(conversations)")}
        for k, t in (("recap", "TEXT"), ("recap_n", "INTEGER"), ("recap_sent", "INTEGER DEFAULT 0")):
            if k not in cols:
                c.execute(f"ALTER TABLE conversations ADD COLUMN {k} {t}")


def build(conv_id: str, force: bool = False) -> str | None:
    init()
    from . import chapters
    with db.conn() as c:
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
    if not conv:
        return None
    conv = dict(conv)
    if not eligible(conv):
        return None
    if conv.get("recap") and conv.get("recap_n") == conv["n_chunks"] and not force:
        return conv["recap"]
    parts = [f"MEETING: {conv.get('title') or ''} · {datetime.fromtimestamp(conv['t0'], TZ):%a %d %b %H:%M} · "
             f"people: {', '.join(p for p in json.loads(conv.get('speakers') or '[]') if not p.startswith(('Speaker', 'Room speaker')))}",
             f"SUMMARY: {conv.get('summary') or ''}"]
    for ch in chapters.get(conv_id):
        line = f"TOPIC {ch['title']}: {ch['summary']}"
        for k in ("decisions", "numbers", "questions"):
            if ch.get(k):
                line += f"\n  {k}: " + "; ".join(it["text"] for it in ch[k])
        parts.append(line)
    with db.conn() as c:
        mine = [dict(r) for r in c.execute("SELECT direction, task, counterparty, deadline FROM commitments WHERE conv_id=? "
                                           "AND merged_into IS NULL", (conv_id,))]
        other = [dict(r) for r in c.execute("SELECT task, owner, said_by FROM commitments_other WHERE conv_id=?", (conv_id,))] \
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='commitments_other'").fetchone() else []
    items = [f"- the user — {t['task']}" + (f" (said: {t['deadline']})" if t.get("deadline") and t["deadline"] != "unspecified" else "")
             for t in mine if t["direction"] == "by_me"]
    items += [f"- {t['counterparty'] or 'someone'} — {t['task']}" + (f" (said: {t['deadline']})" if t.get("deadline") and t["deadline"] != "unspecified" else "")
              for t in mine if t["direction"] == "owed_to_me"]
    items += [f"- {t['owner']} — {t['task']}" for t in other if t.get("owner") and not str(t["owner"]).startswith(("Speaker", "Room speaker", "unknown"))]
    if items:
        parts.append("ACTION ITEMS:\n" + "\n".join(items[:20]))
    try:
        from . import people
        text = people.canonicalize_text(llm.chat_text(RECAP_SYS, "\n".join(parts)[:12000]).strip())
    except Exception as e:
        alerts.log("WARN", "recap failed", err=str(e), conv=conv_id); return None
    with db.conn() as c:
        c.execute("UPDATE conversations SET recap=?, recap_n=? WHERE id=?", (text, conv["n_chunks"], conv_id))
    return text


def pending(limit: int = 1) -> list[str]:
    """Ended, summarised, eligible conversations without a current recap (long ones after their chapters exist)."""
    init()
    from . import chapters
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM conversations WHERE summarized_n = n_chunks AND summary != '' AND (recap IS NULL OR recap_n != n_chunks) "
            "AND t1 < ? AND t0 > ? ORDER BY t0 DESC LIMIT 60", (time.time() - 900, time.time() - 7 * 86400))]
        have_ch = {r[0] for r in c.execute("SELECT conv_id FROM chapters")}
    return [r["id"] for r in rows if eligible(r) and (not chapters.eligible(r) or r["id"] in have_ch)][:limit]


def send_fresh():
    """Telegram once per meeting, only for meetings that ended in the last 3 hours (no floods after a backfill)."""
    init()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, title, recap FROM conversations WHERE recap IS NOT NULL AND COALESCE(recap_sent,0)=0 "
                                           "AND t1 > ?", (time.time() - 3 * 3600,))]
        c.execute("UPDATE conversations SET recap_sent=1 WHERE recap IS NOT NULL AND COALESCE(recap_sent,0)=0 AND t1 <= ?",
                  (time.time() - 3 * 3600,))
    for r in rows:
        alerts.telegram(f"📋 Recap ready — forward as is:\n\n{r['recap']}")
        with db.conn() as c:
            c.execute("UPDATE conversations SET recap_sent=1 WHERE id=?", (r["id"],))
