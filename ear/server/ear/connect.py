"""Connecting AI tools to AIOS Ear's MCP connector without fiddling: one key per tool, and the exact thing to paste.

Every connection gets its own key (revocable on its own, last use shown). Three ways to use it:
  one link     https://<home-server>/ear-mcp/k/<key>/mcp        — the key is inside the link (for tools with only a URL box)
  url + header https://<home-server>/ear-mcp/mcp  +  Authorization: Bearer <key>
  per tool     ready-made command / JSON for Claude Code, Claude Desktop, Cursor, VS Code, Windsurf, Codex
All of it works only on the user's tailnet (the connector is never on the public internet), so a tool must run on a
device signed in to Tailscale.
"""
from __future__ import annotations
import json, re, time
from . import config, db, tokens

TOOLS = {
    "claude-code": "Claude Code",
    "claude-desktop": "Claude Desktop",
    "cursor": "Cursor",
    "vscode": "VS Code (Copilot)",
    "windsurf": "Windsurf",
    "codex": "Codex CLI",
    "other": "Other MCP client",
}


def base_url() -> str:
    host = (config.cfg().get("mcp") or {}).get("public_host") or "aios-host.your-tailnet.ts.net"
    return f"https://{host}/ear-mcp"


def _init():
    with db.conn() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(devices)")}
        if "last_used" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN last_used REAL")
        if "scope" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN scope TEXT")          # 'agent' = read-only, nothing personal


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "tool"


def snippets(key: str, tool: str = "other", server_name: str = "aios-ear") -> dict:
    url = f"{base_url()}/mcp"
    link = f"{base_url()}/k/{key}/mcp"
    hdr = f"Bearer {key}"
    out = {
        "one_link": link,
        "url": url,
        "header": f"Authorization: {hdr}",
        "claude-code": f'claude mcp add --transport http --scope user {server_name} {url} --header "Authorization: {hdr}"',
        "claude-desktop": json.dumps({"mcpServers": {server_name: {"command": "npx", "args": ["-y", "mcp-remote", link]}}}, indent=2),
        "cursor": json.dumps({"mcpServers": {server_name: {"url": url, "headers": {"Authorization": hdr}}}}, indent=2),
        "vscode": json.dumps({"servers": {server_name: {"type": "http", "url": url, "headers": {"Authorization": hdr}}}}, indent=2),
        "windsurf": json.dumps({"mcpServers": {server_name: {"serverUrl": url, "headers": {"Authorization": hdr}}}}, indent=2),
        "codex": f'[mcp_servers.{server_name.replace("-", "_")}]\nurl = "{link}"',
        # On the home server Mac itself the ts.net name resolves to the public Funnel relay (Funnel is on for another port),
        # which resets port 443, so tools running ON the Studio must use the loopback address instead.
        "studio_link": f"http://127.0.0.1:{(config.cfg().get('mcp') or {}).get('port', 8831)}/k/{key}/mcp",
    }
    out["where"] = {
        "claude-code": "Run in Terminal on a Mac/PC signed in to Tailscale. Then /mcp in Claude Code shows it.",
        "claude-desktop": "Claude Desktop → Settings → Developer → Edit Config → paste inside claude_desktop_config.json "
                          "(merge with any existing mcpServers), save, quit and reopen Claude. Needs Node.js (npx).",
        "cursor": "Cursor → Settings → MCP → Add new MCP server, or paste into ~/.cursor/mcp.json.",
        "vscode": "VS Code → Command Palette → 'MCP: Open User Configuration' → paste.",
        "windsurf": "Windsurf → Settings → Cascade → MCP servers → View raw config (~/.codeium/windsurf/mcp_config.json) → paste.",
        "codex": "Append to ~/.codex/config.toml.",
        "other": "Use the one link, or the URL with the Authorization header.",
    }
    return out


def create(name: str, tool: str = "other", scope: str = "full") -> dict:
    """A new key for one tool on one device. Returns the key (shown once) and everything to paste."""
    _init()
    tool = tool if tool in TOOLS else "other"
    dev = f"mcp-{_slug(name)}"
    with db.conn() as c:
        if c.execute("SELECT 1 FROM devices WHERE device_id=? AND revoked_at IS NULL", (dev,)).fetchone():
            dev = f"{dev}-{int(time.time()) % 100000}"          # never silently replace a working connection
    key = tokens.create(dev, f"MCP · {TOOLS[tool]} · {name}" + (" · agent scope" if scope == "agent" else ""), kind="mcp")
    with db.conn() as c:
        c.execute("UPDATE devices SET scope=? WHERE device_id=?", ("agent" if scope == "agent" else "full", dev))
    return {"id": dev, "name": name, "tool": tool, "tool_label": TOOLS[tool], "key": key, **snippets(key, tool)}


def listing() -> list[dict]:
    _init()
    with db.conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT device_id AS id, label, created_at, revoked_at, last_used FROM devices WHERE kind='mcp' ORDER BY revoked_at IS NOT NULL, "
            "COALESCE(last_used, created_at) DESC")]


def revoke(dev: str) -> bool:
    if not dev.startswith("mcp-"):
        return False                                   # this page can only revoke AI-tool keys, never a phone or Mac
    return tokens.revoke(dev)


def touch(dev: str):
    """Record the last time a connection was used (at most once a minute per connection)."""
    now = time.time()
    if now - _last.get(dev, 0) < 60:
        return
    _last[dev] = now
    try:
        _init()
        with db.conn() as c:
            c.execute("UPDATE devices SET last_used=? WHERE device_id=?", (now, dev))
    except Exception:
        pass


_last: dict[str, float] = {}
