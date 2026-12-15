"""Context from the screens: what was the user DOING while this audio was recorded?

For every line of a phone (ambient) recording we look at the Macs' screen memory and the phone's app/media lane at
that moment:
  - an AI tool in front (Claude, Claude Code, ChatGPT, Cursor, Terminal …) and the user is the only voice around
      -> the line is DICTATION to an AI, not a conversation: excluded from conversations, summaries and to-dos
  - a video/streaming site or app in front on a Mac, or the phone playing media
      -> the other voices at that moment are MEDIA (never a person, never a to-do)
"""
from __future__ import annotations
import re
from . import db

AI_RE = re.compile(r"(claude|chatgpt|chat\.openai|openai|gemini|perplexity|copilot|cursor|windsurf|\bcode\b|visual studio code|"
                   r"terminal|iterm|warp|wispr)", re.I)
MEDIA_RE = re.compile(r"(youtube|netflix|hotstar|jiocinema|prime ?video|primevideo|disney|sonyliv|zee5|mx player|vlc|iina|"
                      r"instagram|reels|spotify|podcast)", re.I)


def _around(ts: float, span: float = 45) -> tuple[list[dict], list[dict]]:
    with db.conn() as c:
        try:
            scr = [dict(r) for r in c.execute("SELECT device, app, title, url FROM screens WHERE ts <= ? AND end_ts >= ?",
                                              (ts + span, ts - span))]
        except Exception:
            scr = []
        try:
            act = [dict(r) for r in c.execute("SELECT device, app, title, kind, detail FROM activity WHERE start <= ? AND end >= ?",
                                              (ts + span, ts - span))]
        except Exception:
            act = []
    return scr, act


def what(ts: float) -> str | None:
    """'ai' | 'media' | None for one moment."""
    scr, act = _around(ts)
    mac = [f"{x['app']} {x['title']} {x.get('url') or ''}" for x in scr] + \
          [f"{a['app']} {a['title']}" for a in act if a["device"] in ("laptop", "studio") and a.get("kind", "app") == "app"]
    if any(a.get("kind") == "media" for a in act) or any(MEDIA_RE.search(t) for t in mac):
        return "media"
    if any(AI_RE.search(t) for t in mac):
        return "ai"
    return None


def annotate(doc: dict, chunk: dict) -> dict:
    """Mutates doc: segment['ctx'] = 'dictation' | 'media'; media voices -> speaker 'Media'. Returns counts."""
    t0 = chunk.get("start_epoch") or chunk.get("received_at") or 0
    segs = doc.get("segments") or []
    cache: dict = {}
    def ctx_at(t):
        k = int(t // 30)
        if k not in cache:
            cache[k] = what(t)
        return cache[k]
    dictation = media = 0
    for i, s in enumerate(segs):
        t = t0 + float(s.get("start") or 0)
        c = ctx_at(t)
        if c == "media" and s.get("speaker") not in ("Me",):
            s["ctx"] = "media"; s["speaker"] = "Media"; media += 1
        elif c == "ai" and s.get("speaker") == "Me":
            near_others = any(o.get("speaker") not in ("Me", "Media", None) and abs(float(o.get("start") or 0) - float(s.get("start") or 0)) <= 60
                              for o in segs)
            if not near_others:
                s["ctx"] = "dictation"; dictation += 1
    if dictation or media:
        doc.setdefault("context", {}).update({"dictation_lines": dictation, "media_lines": media})
    return {"dictation": dictation, "media": media}
