"""AIOS Ear MCP connector — lets Claude (Desktop / Code), Cursor or any MCP client read the user's captured life.

Transport: streamable HTTP at http://127.0.0.1:8831/mcp, exposed ONLY on the tailnet via
`tailscale serve --set-path /ear-mcp` → https://aios-host.your-tailnet.ts.net/ear-mcp/mcp  (never Funnel/public).
Auth: `Authorization: Bearer <key>`, or the key inside the link (/ear-mcp/k/<key>/mcp) or ?key=<key>; keys of kind 'mcp'
(or 'ui'). Create/revoke in the app (Connect page) or with ear-admin mcp-token / token revoke.

Privacy: raw transcripts are OFF by default (`mcp.allow_transcripts: false`) — external AI tools can browse the web,
and the original brief forbids transcripts reaching such agents. With it off, tools return summaries, commitments,
people, facts, goals, insights, time and calendar only; the `ask` tool runs the local agent without transcript tools.
Every call is recorded in the audit log (events table, kind 'mcp_call').
"""
from __future__ import annotations
import json, re, time
from datetime import datetime, timedelta

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from . import agent, alerts, brain, config, convo, db, facts, goals, people, tokens
from .notes import TZ

C = config.cfg()
MC = C.get("mcp", {})
ALLOW_TRANSCRIPTS = bool(MC.get("allow_transcripts", False))
ALLOW_WRITES = bool(MC.get("allow_writes", True))

mcp = MCPServer(
    name="aios-ear", title="AIOS Ear — the user's private memory",
    instructions=("Your captured conversations, calls and meetings (from his phone and laptop), turned into "
                  "summaries, commitments, people, facts, goals and insights. Times are IST. Start with "
                  "get_daily_summary for a day, get_commitments for to-dos, get_person for someone, search for "
                  "anything fuzzy, or ask to let the user's local assistant research a question. Record ids in results can "
                  "be cited back to the user; he can open them in the AIOS Ear app."),
    version="1.0.0")


def _day(d: str | None) -> str:
    today = datetime.now(TZ).date()
    if not d or d.lower() == "today":
        return str(today)
    if d.lower() == "yesterday":
        return str(today - timedelta(days=1))
    datetime.strptime(d, "%Y-%m-%d")
    return d


def _audit(tool: str, args: dict):
    db.event("info", "mcp_call", f"{tool} {json.dumps(args, ensure_ascii=False)[:300]}")


def _ready():
    if not config.vault_ok():
        raise RuntimeError("AIOS Ear storage is not mounted on the home server Mac right now")
    convo.init()
    brain.init()



# ------------------------------------------------------------------ scopes
import contextvars, functools
SCOPE = contextvars.ContextVar("ear_mcp_scope", default="full")
AGENT_BLOCKED = {"set_commitment_done", "reject_commitment", "add_fact", "ask"}     # agents: read-only, no free-form research
SENSITIVE = {"personal", "family", "health", "finance", "media-background"}


def _strip(x):
    """Agent scope: drop anything personal (category/kind personal, family, health, finance; family and friends)."""
    if isinstance(x, list):
        return [_strip(i) for i in x if not (isinstance(i, dict) and (
            str(i.get("category") or "").lower() in SENSITIVE or str(i.get("kind") or "").lower() in SENSITIVE
            or str(i.get("relation") or "").lower() in ("family", "friend")))]
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items()}
    return x


def _scoped(fn):
    @functools.wraps(fn)
    def wrap(*a, **kw):
        if SCOPE.get() == "agent":
            if fn.__name__ in AGENT_BLOCKED:
                return {"error": f"{fn.__name__} is not available to agents (read-only access)"}
            return _strip(fn(*a, **kw))
        return fn(*a, **kw)
    return wrap

# ------------------------------------------------------------------ tools
@mcp.tool(description="Health of AIOS Ear: capture devices (phone/Mac) and the processing pipeline.")
@_scoped
def aios_ear_status() -> dict:
    _ready(); _audit("aios_ear_status", {})
    from .server import status_snapshot
    s = status_snapshot()
    return {k: s.get(k) for k in ("vault_ok", "worker_alive", "minutes_today", "chunks_today", "queue_depth", "failures_24h",
                                  "last_sync", "gaps_today_min")} | {"alerts": [a.get("title") for a in s.get("alerts", [])],
                                                                      "phone": s.get("last_heartbeat") and {k: s["last_heartbeat"].get(k) for k in ("state", "battery", "app_version", "received_at")},
                                                                      "devices": s.get("device_heartbeats") or []}


@mcp.tool(description="Everything about one day: conversations (title, summary, who, category), commitments made, "
                      "the written debrief and where the time went. date = YYYY-MM-DD, 'today' or 'yesterday'.")
@_scoped
def get_daily_summary(date: str = "today") -> dict:
    _ready(); d = _day(date); _audit("get_daily_summary", {"date": d})
    with db.conn() as c:
        convs = [agent._conv_card(dict(r)) for r in c.execute("SELECT * FROM conversations WHERE day=? ORDER BY t0", (d,))]
    p = config.path("app_vault") / C["paths"]["capture_notes"] / f"{d}-summary.md"
    debrief = p.read_text(encoding="utf-8").split("---", 2)[-1].strip() if p.exists() else None
    return {"date": d, "minutes_in_conversation": round(sum(c["minutes"] or 0 for c in convs), 1),
            "conversations": convs, "commitments_made": [k for k in agent.t_commitments("all") if k["day"] == d],
            "debrief": debrief, "time": agent.t_time(d, d)}


@mcp.tool(description="Conversations in a date range with summaries; optionally only with one person or one source "
                      "(call | meeting | ambient).")
@_scoped
def list_conversations(start_date: str, end_date: str, person: str | None = None, source: str | None = None) -> list[dict]:
    _ready(); _audit("list_conversations", locals())
    return agent.t_conversations(_day(start_date), _day(end_date), person, source)


@mcp.tool(description="One conversation by id: summary, speakers, commitments" +
                      (" and the full transcript." if ALLOW_TRANSCRIPTS else ". (Raw transcripts are disabled for external tools.)"))
@_scoped
def get_conversation(conversation_id: str) -> dict:
    _ready(); _audit("get_conversation", {"id": conversation_id})
    if ALLOW_TRANSCRIPTS:
        return agent.t_conversation(conversation_id)
    with db.conn() as c:
        r = c.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
    if not r:
        return {"error": "not found"}
    ids = json.loads(r["chunk_ids"])
    with db.conn() as c:
        rows = [dict(x) for x in c.execute(f"SELECT id, direction, task, counterparty, deadline, due_date, done FROM commitments "
                                            f"WHERE chunk_id IN ({','.join('?' * len(ids))})", ids)]
    return agent._conv_card(dict(r)) | agent.chapter_outline(conversation_id) | {"commitments": rows, "transcript": "(disabled for external tools)"}


@mcp.tool(description="Meaning-based search across conversation summaries and known facts" +
                      (" and transcript passages" if ALLOW_TRANSCRIPTS else "") + ". Optional date range and person.")
@_scoped
def search(query: str, start_date: str | None = None, end_date: str | None = None, person: str | None = None) -> list[dict]:
    _ready(); _audit("search", locals())
    kinds = ("conv", "seg", "fact", "chap", "obs") if ALLOW_TRANSCRIPTS else ("conv", "fact", "chap", "obs")
    hits = brain.semantic_search(query + (f" {person}" if person else ""), kinds,
                                 _day(start_date) if start_date else None, _day(end_date) if end_date else None, k=12)
    out = []
    for h in hits:
        if h["kind"] == "obs":
            day, _, cid = h["ref_id"].split("#", 2)
            cid = cid or f"day:{day}"
        else:
            cid = re.split(r"[|#]", h["ref_id"])[0]
        out.append({"type": {"conv": "conversation", "seg": "transcript", "fact": "fact", "chap": "chapter", "obs": "diary"}[h["kind"]],
                    "id": f"fact:{h['ref_id']}" if h["kind"] == "fact" else cid, "day": h["day"], "text": h["text"][:900],
                    "score": h["score"]})
    return out


@mcp.tool(description="Ask the user's local AIOS Ear assistant a question about his life. It researches his records with "
                      "its own tools on the home server Mac (no internet) and returns a cited answer. Good for broad questions.")
@_scoped
def ask(question: str) -> dict:
    _ready(); _audit("ask", {"q": question})
    r = agent.ask(question, [], allow_transcripts=ALLOW_TRANSCRIPTS)
    return {"answer": r["answer"], "sources": r["sources"]}


@mcp.tool(description="To-dos from conversations. status: open|done|all. direction: by_me (The user owes) | owed_to_me. "
                      "Filter by person or due_before (YYYY-MM-DD). Each has the spoken deadline and a resolved due_date.")
@_scoped
def get_commitments(status: str = "open", person: str | None = None, direction: str | None = None,
                    due_before: str | None = None) -> list[dict]:
    _ready(); _audit("get_commitments", locals())
    return agent.t_commitments(status, person, direction, _day(due_before) if due_before else None)


@mcp.tool(description="Mark a commitment done (or not done). commitment_id like 'todo:12' or 12.")
@_scoped
def set_commitment_done(commitment_id: str, done: bool = True) -> dict:
    _ready(); _audit("set_commitment_done", locals())
    if not ALLOW_WRITES:
        return {"error": "writes are disabled for external tools"}
    cid = int(str(commitment_id).split(":")[-1])
    with db.conn() as c:
        r = c.execute("SELECT direction, task FROM commitments WHERE id=?", (cid,)).fetchone()
        if not r:
            return {"error": "not found"}
        c.execute("UPDATE commitments SET done=?, done_at=? WHERE direction=? AND lower(task)=lower(?)",
                  (1 if done else 0, time.time() if done else None, r["direction"], r["task"]))
    return {"ok": True, "task": r["task"], "done": done}


@mcp.tool(description="Remove a to-do that is not the user's (someone else's task) or not a real to-do. The extractor learns "
                      "from it. verdict: not_mine | not_a_task. commitment_id like 'todo:12'.")
@_scoped
def reject_commitment(commitment_id: str, verdict: str = "not_mine", note: str | None = None) -> dict:
    _ready(); _audit("reject_commitment", locals())
    if not ALLOW_WRITES:
        return {"error": "writes are disabled for external tools"}
    from . import todos
    return todos.reject(int(str(commitment_id).split(":")[-1]), verdict if verdict in ("not_mine", "not_a_task") else "not_mine", note)


@mcp.tool(description="People the user talks to, with time together, last conversation and open loops.")
@_scoped
def get_people() -> list[dict]:
    _ready(); _audit("get_people", {})
    out = []
    for p in people.all_people():
        pr = people.profile(p["name"]) or {}
        if pr.get("conversations") or pr.get("i_owe") or pr.get("they_owe"):
            out.append({"name": p["name"], "relation": p.get("relation"), "minutes_together": pr.get("minutes_together"),
                        "last_spoke": pr.get("last_spoke"), "owner_owes": len(pr.get("i_owe", [])), "they_owe": len(pr.get("they_owe", []))})
    return out


@mcp.tool(description="One person: relation, relationship brief, recent conversations, what each side owes.")
@_scoped
def get_person(name: str) -> dict:
    _ready(); _audit("get_person", {"name": name})
    r = agent.t_person(name)
    if "error" not in r:
        r["brief"] = people.brief(r["name"])
    return r


@mcp.tool(description="Durable facts about the user (people, projects, preferences, habits, plans). status: confirmed facts "
                      "are verified by the user; pending ones are unreviewed.")
@_scoped
def get_facts(category: str | None = None) -> list[dict]:
    _ready(); _audit("get_facts", locals())
    return agent.t_facts(category)


@mcp.tool(description="Add a fact about the user (stored as confirmed). category: core, work, projects, people, "
                      "preferences, habits, health, family, skills, learnings, plans.")
@_scoped
def add_fact(text: str, category: str = "core") -> dict:
    _ready(); _audit("add_fact", locals())
    if not ALLOW_WRITES:
        return {"error": "writes are disabled for external tools"}
    with db.conn() as c:
        fid = c.execute("INSERT INTO facts(text, category, status, confidence, day, created, updated) VALUES (?,?,?,?,?,?,?)",
                        (text.strip()[:200], category if category in facts.CATEGORIES else "core", "confirmed", "high",
                         _day("today"), time.time(), time.time())).lastrowid
    facts.set_status(fid, "confirmed")
    return {"ok": True, "id": f"fact:{fid}"}


@mcp.tool(description="The ongoing matters in the user's life (projects, operational issues, hiring, job search) with where each "
                      "stands and what's next. Optional query to find one; pass an id (thread:N) to get its dated timeline.")
@_scoped
def get_threads(query: str | None = None, id: str | None = None) -> dict | list:
    _ready(); _audit("get_threads", locals())
    return agent.t_thread(id) if id else agent.t_threads(query)


@mcp.tool(description="Dated diary of what happened and was decided (from conversation summaries), plus facts that changed "
                      "(old -> new, with dates). Use for 'what happened with X', 'when did Y change'.")
@_scoped
def get_timeline(start_date: str, end_date: str, person: str | None = None, topic: str | None = None) -> dict:
    _ready(); _audit("get_timeline", locals())
    return agent.t_timeline(_day(start_date), _day(end_date), person, topic)


@mcp.tool(description="Your goals with progress over the last 7 days (time talking + on the Mac, related to-dos).")
@_scoped
def get_goals() -> list[dict]:
    _ready(); _audit("get_goals", {})
    return agent.t_goals()


@mcp.tool(description="Insights inbox: follow-ups (overdue / waiting on others), pre-meeting briefs, patterns, weekly reviews.")
@_scoped
def get_insights(unread_only: bool = False, limit: int = 20) -> list[dict]:
    _ready(); _audit("get_insights", locals())
    with db.conn() as c:
        q = "SELECT id, ts, kind, title, body, read FROM insights" + (" WHERE read=0" if unread_only else "") + " ORDER BY ts DESC LIMIT ?"
        return [{**dict(r), "when": datetime.fromtimestamp(r["ts"], TZ).strftime("%Y-%m-%d %H:%M")} for r in c.execute(q, (min(limit, 100),))]


@mcp.tool(description="Where time went between two dates: minutes in conversation and on the Mac, by category.")
@_scoped
def get_time_breakdown(start_date: str, end_date: str) -> dict:
    _ready(); _audit("get_time_breakdown", locals())
    return agent.t_time(_day(start_date), _day(end_date))


@mcp.tool(description="Calendar events between two dates (from the user's Mac calendars).")
@_scoped
def get_calendar(start_date: str, end_date: str) -> list[dict]:
    _ready(); _audit("get_calendar", locals())
    return agent.t_calendar(_day(start_date), _day(end_date))


# ------------------------------------------------------------------ auth + app
class BearerAuth:
    """Only tokens of kind 'mcp' or 'ui' may use the connector (phone/Mac capture tokens can't read data)."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        hdr = dict(scope.get("headers") or {}).get(b"authorization", b"").decode()
        key = hdr.split(" ", 1)[1].strip() if hdr.lower().startswith("bearer ") else None
        path = scope.get("path") or ""
        m = re.match(r"^/k/([A-Za-z0-9_\-]{20,200})(/.*)?$", path)
        if m:                                      # one-link form: /ear-mcp/k/<key>/mcp (for tools with only a URL box)
            key = key or m.group(1)
            scope = dict(scope, path=m.group(2) or "/mcp", raw_path=(m.group(2) or "/mcp").encode())
        elif not key:                              # ...or ?key=<key>
            qm = re.search(rb"(?:^|&)key=([A-Za-z0-9_\-]{20,200})", scope.get("query_string") or b"")
            key = qm.group(1).decode() if qm else None
        dev = tokens.verify(key) if key else None
        kind = None
        if dev:
            with db.conn() as c:
                r = c.execute("SELECT kind FROM devices WHERE device_id=?", (dev,)).fetchone()
                kind = r["kind"] if r else None
        if kind not in ("mcp", "ui"):
            body = b'{"error":"AIOS Ear MCP: missing or invalid token"}'
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
            await send({"type": "http.response.body", "body": body})
            return
        scope.setdefault("state", {})["mcp_client"] = dev
        with db.conn() as c:
            r = c.execute("SELECT scope FROM devices WHERE device_id=?", (dev,)).fetchone() \
                if "scope" in {x[1] for x in c.execute("PRAGMA table_info(devices)")} else None
        SCOPE.set((r[0] if r else None) or "full")
        from . import connect
        connect.touch(dev)
        return await self.app(scope, receive, send)


def build_app():
    hosts = ["127.0.0.1:*", "localhost:*", "aios-host.your-tailnet.ts.net", "aios-host.your-tailnet.ts.net:*",
             f"{C['server']['bind_tailnet']}:*", "owner-home-server:*"]
    sec = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=[])
    return BearerAuth(mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                              transport_security=sec))


def main():
    port = MC.get("port", 8831)
    alerts.log("INFO", "AIOS Ear MCP starting", port=port, transcripts=ALLOW_TRANSCRIPTS, writes=ALLOW_WRITES)
    uvicorn.run(build_app(), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
