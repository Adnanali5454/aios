"""Names & jargon awareness for transcripts.

1. whisper_prompt(): a short list of names/terms given to Whisper as its initial prompt, which biases decoding toward
   the right spellings (research: Whisper's prompt channel for contextual biasing).
2. fix(doc): a conservative, deterministic spelling fix: a word that SOUNDS like a known name/term (Hinglish-aware
   phonetic key + edit similarity) is replaced, e.g. "sammi" -> "Sami", "maiya" -> "Maya". Common words are
   protected (learned from the transcripts themselves), and every change is recorded on the segment.
"""
from __future__ import annotations
import difflib, json, re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from . import config

def _cfg() -> dict:
    return config.cfg().get("vocabulary") or {}


_GLOSS: dict = {"mtime": None, "data": {}}


def glossary() -> dict:
    """The the user-editable glossary (Vault/95-AIOS/ear/glossary.yaml), re-read whenever the file changes."""
    import yaml
    p = Path(str(_cfg().get("glossary") or ""))
    try:
        mt = p.stat().st_mtime
    except Exception:
        return {}
    if _GLOSS["mtime"] != mt:
        try:
            _GLOSS["data"] = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception as e:
            from . import alerts
            alerts.log("WARN", "glossary unreadable; using the last good copy", err=str(e))
        _GLOSS["mtime"] = mt
    return _GLOSS["data"]


def _entries(section: str | None = None) -> list[dict]:
    g = glossary()
    secs = [section] if section else ["people", "orgs_products", "ops_terms"]
    return [e for s in secs for e in (g.get(s) or []) if isinstance(e, dict) and e.get("canonical")]


def terms() -> list[str]:
    v = _cfg()
    gl = [e["canonical"] for e in _entries()]
    return list(dict.fromkeys((v.get("names") or []) + gl + (v.get("terms") or [])))


def people_names() -> list[str]:
    return list(dict.fromkeys((_cfg().get("names") or []) + [e["canonical"] for e in _entries("people")]))


def mishearings() -> list[tuple[re.Pattern, str]]:
    """Known mis-hearings -> canonical spelling (entries marked review: true wait for the user's yes)."""
    out = []
    for e in _entries():
        if e.get("review"):
            continue
        for v in e.get("variants") or []:
            v = str(v).strip()
            if v and v.lower() != e["canonical"].lower():
                out.append((re.compile(rf"(?<![\w-]){re.escape(v)}(?![\w-])", re.I), e["canonical"]))
    return sorted(out, key=lambda x: -len(x[0].pattern))          # longest phrases first


def canonical_line() -> str:
    """For the extractor: the right spellings of people, products and jargon."""
    t = [e["canonical"] for e in _entries()]
    return ("Canonical spellings (use exactly these): " + ", ".join(dict.fromkeys(t)) + ".") if t else ""


def whisper_prompt() -> str | None:
    if not _cfg().get("whisper_prompt"):
        return None
    t = terms()[:70]                                  # Whisper's prompt window is ~224 tokens
    return (", ".join(t) + ".") if t else None


_MAP = [("ph", "f"), ("sh", "s"), ("ch", "c"), ("kh", "k"), ("gh", "g"), ("bh", "b"), ("dh", "d"), ("th", "t"),
        ("z", "j"), ("w", "v"), ("q", "k"), ("ck", "k"), ("ee", "i"), ("oo", "u"), ("y", "i")]


def key(word: str) -> str:
    w = re.sub(r"[^a-z]", "", word.lower())
    for a, b in _MAP:
        w = w.replace(a, b)
    w = re.sub(r"(.)\1+", r"\1", w)                 # "aa" -> "a", "shh" -> "s"
    return w


@lru_cache(maxsize=1)
def _protected() -> frozenset:
    """Words that appear often in the user's transcripts are real words, never 'corrected' (data-driven stoplist)."""
    from . import db
    cnt = Counter()
    try:
        with db.conn() as c:
            paths = [r[0] for r in c.execute("SELECT transcript_path FROM chunks WHERE status='done' AND transcript_path IS NOT NULL "
                                              "ORDER BY received_at DESC LIMIT 600")]
        for p in paths:
            try:
                for w in json.loads(Path(p).read_text(encoding="utf-8")).get("text", "").split():
                    cnt[re.sub(r"[^a-z]", "", w.lower())] += 1
            except Exception:
                pass
    except Exception:
        pass
    vocab_lower = {t.lower() for t in terms()}
    words = {w for w, n in cnt.items() if n >= 3 and w not in vocab_lower}
    try:                                            # every English dictionary word is a real word
        words |= {w.strip().lower() for w in open("/usr/share/dict/words", encoding="utf-8") if w.strip().islower()}
    except Exception:
        pass
    words |= HINDI_COMMON
    return frozenset(words - vocab_lower)


# common Hindi/Urdu words in romanised transcripts that sound like names ("aadhi" = half, "navi", "adhyaay" = chapter)
HINDI_COMMON = {"aadhi", "adhi", "aadha", "adha", "navi", "nayi", "naya", "adhyaay", "adhyaap", "sahi", "saath", "sath",
                "sain", "puja", "pooja", "punjab", "sandeep", "sunni", "siddh", "siddha", "sided", "shaadi", "shadi",
                "shabash", "shaabash", "rakh", "rakha", "rakhi", "rakhe", "rakho", "nafa", "muskaan", "muskan"} - set()


def _match(word: str, table: list[tuple[str, str]]) -> str | None:
    raw = re.sub(r"[^A-Za-z]", "", word)
    if len(raw) < 5 or raw.lower() in _protected():
        return None
    k = key(raw)
    best, score = None, 0.0
    for term, tk in table:
        if raw.lower() == term.lower():
            return None                              # already right
        if not tk or tk[0] != k[:1] or abs(len(tk) - len(k)) > (1 if len(tk) < 6 else 2):
            continue
        r = difflib.SequenceMatcher(None, k, tk).ratio()
        if r > score:
            best, score = term, r
    need = 0.9 if raw[:1].isupper() else 0.84      # a capitalised word may be a different real person
    return best if score >= need else None


def fix_phrases(doc: dict) -> int:
    """Glossary mis-hearings ("Event Dip" -> "the company"): exact phrases only, every change recorded on the line."""
    table = mishearings()
    if not table:
        return 0
    n = 0
    for s in doc.get("segments", []):
        t0 = s.get("text") or ""
        t = t0
        for rx, canon in table:
            t, k = rx.subn(canon, t)
            if k:
                s.setdefault("corrections", []).append([rx.pattern, canon, k])
                n += k
        if t != t0:
            s["text"] = t
    if n:
        doc["text"] = " ".join(s["text"] for s in doc.get("segments", []))
    return n


def fix(doc: dict) -> int:
    """Mutates doc['segments'][*]['text']; returns the number of words changed."""
    if not _cfg().get("spelling_fix"):
        return 0
    n = fix_phrases(doc)
    table = [(t, key(t)) for t in people_names() if " " not in t and len(t) >= 4]   # names only
    for s in doc.get("segments", []):
        changes = []
        def rep(m):
            nonlocal n
            w = m.group(0)
            t = _match(w, table)
            if not t:
                return w
            changes.append([w, t]); n += 1
            return t
        new = re.sub(r"[A-Za-z]{4,}", rep, s.get("text") or "")
        if changes:
            s["text"] = new
            s.setdefault("corrections", []).extend(changes)
    if n:
        doc["text"] = " ".join(s["text"] for s in doc.get("segments", []))
    return n
