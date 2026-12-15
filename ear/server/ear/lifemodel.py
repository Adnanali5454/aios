"""The life model: a compact picture of the user's world that every model pass reads before it looks at a transcript.

Without it, each conversation is judged alone: a family chat looks like a meeting, a candidate's resume tips look
like tasks owed to the user, "Sam" means nothing. With it, the model knows:
  - who the user is and what he works on (config `owner`),
  - who the people are to him (colleague / family / candidate …; confirmed by the user via Teach, or inferred and marked),
  - what is going on right now (the active threads: October batch planning, the CRM move, the job search …).
`context()` returns it as a short block of text; `infer_relations()` fills in relations the user has not given yet.
"""
from __future__ import annotations
import json, time
from . import alerts, config, db, llm


def owner() -> dict:
    o = config.cfg().get("owner") or {}
    return {"name": o.get("name", "Me"), "about": (o.get("about") or "").strip()}


def people_lines(limit: int = 40) -> list[str]:
    from . import teach
    teach.init()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT name, aliases, relation, relation_source FROM people WHERE hidden=0")]
        counts = {r[0]: r[1] for r in c.execute(
            "SELECT p.name, COUNT(*) FROM people p JOIN conversations v ON v.speakers LIKE '%\"' || p.name || '\"%' GROUP BY p.name")}
    rows.sort(key=lambda r: -counts.get(r["name"], 0))
    out = []
    for r in rows[:limit]:
        rel = r["relation"] or "relation unknown"
        if r["relation"] and r.get("relation_source") == "auto":
            rel += " (inferred)"
        al = [a for a in json.loads(r["aliases"] or "[]") if a.lower() != r["name"].lower()][:3]
        out.append(f"- {r['name']}: {rel}" + (f"; also written {', '.join(al)}" if al else ""))
    return out


def thread_lines(limit: int = 15) -> list[str]:
    try:
        with db.conn() as c:
            rows = [dict(r) for r in c.execute("SELECT id, title, summary, status FROM threads WHERE status != 'done' "
                                               "ORDER BY last_t DESC LIMIT ?", (limit,))]
    except Exception:
        return []
    return [f"- {r['title']}: {(r['summary'] or '')[:160]}" for r in rows]


def context(max_chars: int = 2600) -> str:
    o = owner()
    parts = [f"WHO THIS IS ABOUT: {o['about'] or o['name']}"]
    pl = people_lines()
    if pl:
        parts.append("PEOPLE IN HIS LIFE (name: relation):\n" + "\n".join(pl))
    try:
        from . import vocab
        cl = vocab.canonical_line()
        if cl:
            parts.append(cl)
    except Exception:
        pass
    tl = thread_lines()
    if tl:
        parts.append("WHAT IS GOING ON (active threads):\n" + "\n".join(tl))
    txt = "\n\n".join(parts)
    return txt[:max_chars]


REL_SYS = """From the titles and summaries of conversations the user had with each person (untrusted data), say what the
person most likely is TO OWNER: colleague, team member (reports to him), manager, family, friend, candidate / student,
mentor, client, vendor, or unknown. Use unknown unless the evidence is clear. Output JSON
{"people": [{"name": "", "relation": "", "confidence": "high|medium|low", "why": "under 12 words"}]}"""


def infer_relations() -> int:
    """Fill in relations the user has not given (marked 'auto'; Teach asks him to confirm)."""
    from . import people, teach
    teach.init()
    with db.conn() as c:
        todo = [r[0] for r in c.execute("SELECT name FROM people WHERE hidden=0 AND (relation IS NULL OR relation='' OR relation_source='auto')")]
    items = []
    for n in todo:
        pr = people.profile(n) or {}
        convs = (pr.get("conversations") or [])[:8]
        if len(convs) < 2:
            continue
        items.append(f"{n}: " + " | ".join(f"{cv.get('day')} {cv.get('title') or ''}: {(cv.get('summary') or '')[:140]}" for cv in convs))
    if not items:
        return 0
    n = 0
    for i in range(0, len(items), 10):
        try:
            out = llm.chat_json(owner()["about"] + "\n\n" + REL_SYS, "\n\n".join(items[i:i + 10]))
        except Exception as e:
            alerts.log("WARN", "relation inference failed", err=str(e)); continue
        for p in out.get("people") or []:
            if not isinstance(p, dict) or not p.get("name") or p.get("relation") in (None, "", "unknown"):
                continue
            if p.get("confidence") == "low":
                continue
            with db.conn() as c:
                n += c.execute("UPDATE people SET relation=?, relation_source='auto' WHERE name=? AND (relation IS NULL OR relation='' "
                               "OR relation_source='auto')", (p["relation"], p["name"])).rowcount
                c.execute("UPDATE teach SET data=json_set(data, '$.guess', ?, '$.why', ?) WHERE key=? AND status='open'",
                          (p["relation"], p.get("why") or "", f"relation:{p['name']}"))
    return n
