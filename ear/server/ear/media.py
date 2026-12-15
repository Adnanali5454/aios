"""Phone media (reels, YouTube, podcasts) is not a conversation.

The phone reports `media_playing` when it was playing audio itself during a chunk (AudioManager.isMusicActive).
If it was, and the user's own voice is a small share of the speech, the chunk is MEDIA:
  - every non-the user voice is labelled "Media" (never a person's name, never learned as a voice),
  - no summary/to-dos/facts are extracted, and it is left out of conversations, digests and the daily debrief.
If the user is really talking while something plays, it stays a conversation, but voices are never auto-named.
"""
from __future__ import annotations

MEDIA = "Media"
OWNER_SHARE_MIN = 0.35          # below this share of the words, the chunk is the phone playing media


def owner_share(doc: dict) -> float:
    words = [(s.get("speaker"), len((s.get("text") or "").split())) for s in doc.get("segments", [])]
    tot = sum(n for _, n in words)
    return (sum(n for sp, n in words if sp == "Me") / tot) if tot else 0.0


def is_media(doc: dict, chunk: dict) -> bool:
    return bool(chunk.get("media_playing") or doc.get("media_playing")) and chunk.get("source") == "ambient" \
        and owner_share(doc) < OWNER_SHARE_MIN


def confirmed_by_content(ex: dict, chunk: dict) -> bool:
    """The phone was playing media AND the summariser judged the content to be broadcast/media. Needed because a
    narrator's voice through the phone speaker can match the user's voiceprint (an audiobook scored 0.91)."""
    return bool(chunk.get("media_playing")) and chunk.get("source") == "ambient" and \
        (ex.get("category") == "media-background" or bool(ex.get("broadcast_like")))


def relabel(doc: dict, include_owner: bool = False) -> int:
    """Non-the user voices (or every voice, when the content itself is media) -> 'Media'. Returns lines changed."""
    n = 0
    old = set()
    for s in doc.get("segments", []):
        if (include_owner or s.get("speaker") != "Me") and s.get("speaker") != MEDIA:
            old.add(s.get("speaker")); s["speaker"] = MEDIA; n += 1
    sp = doc.setdefault("speakers", {})
    sp["labels"] = sorted({s.get("speaker") for s in doc.get("segments", []) if s.get("speaker")})
    emb = sp.get("embeddings") or {}
    for k in list(emb):
        if k in old:
            emb.pop(k)                       # media voices are never kept for naming
    sp["media"] = True
    return n


def extraction(doc: dict, model: str) -> dict:
    share = owner_share(doc)
    return {"model": model, "media": True, "category": "media-background", "broadcast_like": True,
            "summary": "The phone was playing media (reels/videos/audio)" + (" while the user said a few words." if share > 0 else "."),
            "people": [], "participants": [], "topics": [], "action_items": [], "decisions": [],
            "commitments_by_me": [], "commitments_owed_to_me": [], "decisions_made": [], "owner_share": round(share, 2)}
