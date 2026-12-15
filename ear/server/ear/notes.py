"""Distilled Obsidian notes in Vault. NEVER raw transcripts — those stay in Capture-Private.

  ambient  -> 00-Inbox/Capture/YYYY-MM-DD.md            (regenerated from the ledger each time)
  call     -> 00-Inbox/Calls/<Contact>/YYYY-MM-DD_HHMM.md
Each entry links back to its raw transcript by ID only (`capture:<id>`).
"""
from __future__ import annotations
import json, os, re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import yaml
from . import config, db

TZ = ZoneInfo(config.cfg()["watchdog"]["timezone"])


def local_dt(chunk: dict) -> datetime:
    ep = chunk.get("start_epoch") or chunk["received_at"]
    return datetime.fromtimestamp(ep, TZ)


def safe_folder(name: str) -> str:
    """Keep Hindi/Urdu/emoji, drop path-hostile characters (F17)."""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", (name or "").strip()).strip(" .-")
    return s[:80] or "Unknown"


def _atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _front(d: dict) -> str:
    return "---\n" + yaml.safe_dump(d, sort_keys=False, allow_unicode=True).strip() + "\n---\n\n"


def _items(ex: dict) -> list[str]:
    out = []
    for c in ex.get("commitments_by_me", []):
        who = f" → {c['owed_to']}" if c.get("owed_to") else ""
        dl = f" · due: {c['deadline']}" if c.get("deadline") else ""
        unv = " ❔ speaker unverified" if c.get("speaker_unverified") else ""
        out.append(f"- [ ] **I owe**{who}: {c['task']}{dl} _({c.get('confidence', '?')}{unv})_")
    for c in ex.get("commitments_owed_to_me", []):
        who = f" {c['owed_by']}" if c.get("owed_by") else " someone"
        dl = f" · due: {c['deadline']}" if c.get("deadline") else ""
        out.append(f"- [ ] **Owed to me** by{who}: {c['task']}{dl} _({c.get('confidence', '?')})_")
    return out


def _load_ex(chunk: dict) -> dict:
    try:
        return json.loads(Path(chunk["extraction_path"]).read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_call_note(chunk: dict, ex: dict) -> str:
    dt = local_dt(chunk)
    contact = safe_folder(chunk.get("counterparty") or "Unknown")
    path = config.path("app_vault") / config.cfg()["paths"]["call_notes"] / contact / f"{dt:%Y-%m-%d_%H%M}.md"
    fm = {"type": "call-summary", "source": "aios-ear", "capture_id": chunk["id"], "contact": chunk.get("counterparty"),
          "direction": chunk.get("direction"), "sim": chunk.get("sim"), "date": f"{dt:%Y-%m-%d}", "time": f"{dt:%H:%M}",
          "duration_min": round((chunk.get("audio_duration_s") or 0) / 60, 1), "category": ex.get("category"),
          "people": ex.get("people", []), "topics": ex.get("topics", []), "tags": ["aios-ear", "call"]}
    body = [f"# Call · {chunk.get('counterparty') or 'Unknown'} · {dt:%d %b %Y %H:%M}", "",
            ex.get("summary", "").strip(), ""]
    if ex.get("decisions"):
        body += ["## Decisions", *[f"- {d}" for d in ex["decisions"]], ""]
    items = _items(ex)
    if items:
        body += ["## Commitments", *items, ""]
    if ex.get("action_items"):
        body += ["## Action items", *[f"- {a}" for a in ex["action_items"]], ""]
    body += [f"_Raw transcript: `capture:{chunk['id']}` (Capture-Private, local-only)_"]
    _atomic_write(path, _front(fm) + "\n".join(body) + "\n")
    return str(path)


def write_day_note(day: str) -> str:
    """Regenerate the ambient day note from all extracted chunks of that local day."""
    a = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ).timestamp()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM chunks WHERE status='done' AND COALESCE(start_epoch, received_at) >= ? "
            "AND COALESCE(start_epoch, received_at) < ? ORDER BY COALESCE(start_epoch, received_at)", (a, a + 86400))]
    path = config.path("app_vault") / config.cfg()["paths"]["capture_notes"] / f"{day}.md"
    total = sum((r.get("audio_duration_s") or 0) for r in rows) / 60
    fm = {"type": "capture-day", "source": "aios-ear", "date": day, "chunks": len(rows),
          "minutes_in_conversation": round(total, 1), "tags": ["aios-ear", "capture"]}
    body = [f"# Capture · {day}", "",
            f"{len(rows)} chunks · {total:.0f} min in conversation (captured speech only — not a full time audit).", ""]
    all_items = []
    frag = [r for r in rows if _load_ex(r).get("fragment")]
    if frag:
        body.append(f"_{len(frag)} short fragments ({sum((r.get('audio_duration_s') or 0) for r in frag) / 60:.1f} min) are "
                    f"summarised per conversation in the hourly digest and [[{day}-summary]]._\n")
    for r in rows:
        ex = _load_ex(r)
        if ex.get("fragment"):
            all_items += _items(ex)
            continue
        dt = local_dt(r)
        if r["source"] == "meeting":
            from .hourly import app_name
            label = "🖥 online meeting (" + app_name(r.get("counterparty")) + ")"
        else:
            label = "📞 " + (r.get("counterparty") or "call") if r["source"] == "call" else "🎙️ ambient"
        body.append(f"## {dt:%H:%M} · {label} · `{ex.get('category', '?')}`")
        body.append(ex.get("summary", "").strip())
        if r["source"] == "call" and r.get("note_path"):
            rel = os.path.relpath(r["note_path"], config.path("app_vault"))
            body.append(f"Call note: [[{rel[:-3]}]]")
        its = _items(ex)
        all_items += its
        body += its
        body += [f"_`capture:{r['id']}`_", ""]
    if all_items:
        uniq = list(dict.fromkeys(all_items))    # exact repeats; semantic merge lives in YYYY-MM-DD-todos.md
        body[4:4] = ["## All commitments today", *uniq, f"_Merged list: [[{day}-todos]]_", ""]
    _atomic_write(path, _front(fm) + "\n".join(body) + "\n")
    return str(path)
