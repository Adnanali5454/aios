"""Speaker names from the meeting app's screen (sent by AIOS Ear for Mac as `speaker_timeline`).

Teams/Zoom/Meet mark who is speaking; the Mac app samples that once a second through the Accessibility API and
sends [[offset_s, [names]], ...] with every 5-minute chunk. For each line of the CALL audio, if the screen showed
exactly one person speaking for most of it, that is who said it — more reliable than any voice model when several
remote people share one audio stream. Lines the screen attributes to the user are his own voice coming back through the
call and are dropped when his mic already has them.
"""
from __future__ import annotations
import re

MIN_SHARE = 0.6          # the named person must be shown speaking for >= 60% of the line


def _intervals(timeline: list, end: float) -> list[tuple[float, float, list[str]]]:
    clean = lambda x: re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]", "", str(x)).strip()   # Teams adds LTR marks
    ev = sorted(((float(t), [clean(x) for x in n if clean(x)]) for t, n in timeline if isinstance(n, list)), key=lambda x: x[0])
    out = []
    for i, (t, names) in enumerate(ev):
        t2 = ev[i + 1][0] if i + 1 < len(ev) else end
        if t2 > t:
            out.append((t, t2, names))
    return out


def _canonical(names: list[str]) -> dict[str, str]:
    """'Alex Sharma' on screen -> 'Alex' when exactly one known person has that first name (and remember the alias)."""
    import json
    from . import db
    try:
        with db.conn() as c:
            people = [dict(r) for r in c.execute("SELECT id, name, aliases FROM people")]
    except Exception:
        return {}
    out = {}
    for n in names:
        if n == "Me":
            continue
        exact = [p for p in people if p["name"].lower() == n.lower() or n.lower() in [a.lower() for a in json.loads(p["aliases"] or "[]")]]
        if exact:
            out[n] = exact[0]["name"]; continue
        first = n.split()[0].lower() if n.split() else ""
        cands = [p for p in people if p["name"].lower() == first]
        if len(cands) == 1:
            out[n] = cands[0]["name"]
            al = json.loads(cands[0]["aliases"] or "[]")
            if n not in al:
                with db.conn() as c:
                    c.execute("UPDATE people SET aliases=? WHERE id=?", (json.dumps(al + [n]), cands[0]["id"]))
    return out


def apply(doc: dict, meta: dict) -> dict:
    """Mutates doc: names call-audio lines from the screen timeline. Returns a small report."""
    tl = meta.get("speaker_timeline") or []
    canon = _canonical(sorted({n for _, ns in tl if isinstance(ns, list) for n in ns}))
    tl = [[t, [canon.get(n, n) for n in ns]] for t, ns in tl if isinstance(ns, list)]
    segs = doc.get("segments") or []
    if not tl or not segs:
        return {"used": False}
    end = max((s.get("end") or 0) for s in segs) + 1
    iv = _intervals(tl, end)
    named = dropped = 0
    keep = []
    for s in segs:
        if s.get("ch") == "mic" and s.get("speaker") == "Me":
            keep.append(s); continue
        dur = max(0.1, s["end"] - s["start"])
        share: dict[str, float] = {}
        for a, b, names in iv:
            o = min(b, s["end"]) - max(a, s["start"])
            if o > 0 and len(names) == 1:                # only unambiguous moments (one person marked speaking)
                share[names[0]] = share.get(names[0], 0) + o
        if share:
            who, secs = max(share.items(), key=lambda x: x[1])
            if secs / dur >= MIN_SHARE:
                if who == "Me":
                    mine = any(m.get("ch") == "mic" and m.get("speaker") == "Me" and
                               min(m["end"], s["end"]) - max(m["start"], s["start"]) > 0.3 * dur for m in segs)
                    if mine:
                        dropped += 1; continue           # Your own voice returning through the call
                if s.get("speaker") != who:
                    s["voice_label"] = s.get("speaker")
                    s["speaker"] = who
                s["screen_id"] = True
                named += 1
        keep.append(s)
    doc["segments"] = keep
    sp = doc.setdefault("speakers", {})
    sp["labels"] = sorted({s.get("speaker") for s in keep if s.get("speaker")})
    sp["screen_names"] = {"lines_named": named, "returned_owner_dropped": dropped, "source": meta.get("speaker_source")}
    return {"used": True, "named": named, "dropped": dropped}
