#!/usr/bin/env python3
"""aios-ear-test.py — run the AIOS Ear intelligence layer (brief §13) on ONE transcript, today.

No phone, no ingest endpoint, no NATS. Local Ollama only (qwen3.6:35b-a3b-32k).
Uses the exact same prompts as the live pipeline (server/ear/extract.py, server/ear/daily.py).

  aios-ear-test.py <transcript.txt | transcript.json> [--out DIR]

Plain text: one utterance per line. Optional speaker labels ("The user: ...", "Maya: ...") and optional
timestamps ("[09:15] the user: ..." or "09:15 the user: ..."). JSON: a list of {"speaker","text","start"?,"time"?}
or an AIOS Ear transcript (with "segments").

Outputs: commitments.json/.md, summary.md, time.md -> /Volumes/Vault/Capture-Private/test-run/<stamp>/ (and stdout).
"""
from __future__ import annotations
import argparse, json, re, sys, time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from ear import extract, llm, config  # noqa: E402
from ear.daily import SUMMARY_SYS  # noqa: E402

TS = re.compile(r"^\s*\[?(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2}))?\]?\s*")
SPK = re.compile(r"^(?P<spk>[A-Z][\w .'-]{0,30}?):\s+(?P<text>.+)$")


def parse(path: Path) -> list[dict]:
    if path.suffix == ".json":
        d = json.loads(path.read_text(encoding="utf-8"))
        segs = d["segments"] if isinstance(d, dict) else d
        return [{"speaker": s.get("speaker"), "text": s["text"],
                 "t": s.get("start") if s.get("start") is not None else _clock(s.get("time"))} for s in segs]
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        t = None
        m = TS.match(line)
        if m:
            t = int(m["h"]) * 3600 + int(m["m"]) * 60 + int(m["s"] or 0)
            line = line[m.end():]
        m = SPK.match(line)
        spk, text = (m["spk"].strip(), m["text"]) if m else (None, line)
        out.append({"speaker": spk, "text": text, "t": t})
    return out


def _clock(v):
    if not v:
        return None
    m = TS.match(str(v))
    return int(m["h"]) * 3600 + int(m["m"]) * 60 + int(m["s"] or 0) if m else None


def as_transcript(utts: list[dict]) -> dict:
    base = next((u["t"] for u in utts if u["t"] is not None), 0) or 0
    segs = [{"start": (u["t"] - base) if u["t"] is not None else i * 5.0, "end": 0, "text": u["text"],
             "speaker": u["speaker"]} for i, u in enumerate(utts)]
    return {"segments": segs, "text": " ".join(u["text"] for u in utts)}


def segment_blocks(utts: list[dict], size: int = 8) -> list[list[dict]]:
    """Paragraph-ish blocks: split on time gaps > 5 min if timed, else every `size` utterances."""
    blocks, cur = [], []
    for u in utts:
        if cur and ((u["t"] is not None and cur[-1]["t"] is not None and u["t"] - cur[-1]["t"] > 300)
                    or (u["t"] is None and len(cur) >= size)):
            blocks.append(cur)
            cur = []
        cur.append(u)
    if cur:
        blocks.append(cur)
    return blocks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--out", default="/Volumes/Vault/Capture-Private/test-run")
    a = ap.parse_args()
    utts = parse(Path(a.file))
    if not utts:
        sys.exit("no utterances found")
    out = Path(a.out) / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    tr = as_transcript(utts)
    meta = {"source": "test", "start_ts": None}
    block = extract.fmt_transcript(tr, meta)
    t0 = time.time()

    # 1. commitments (13.1)
    print("── 13.1 commitments …", file=sys.stderr)
    com = extract.pass_commitments(block)
    (out / "commitments.json").write_text(json.dumps(com, ensure_ascii=False, indent=1))
    md = ["# Commitments (13.1)", "", "## I owe"]
    md += [f"- [ ] {c['task']}" + (f" → {c['owed_to']}" if c.get("owed_to") else "") +
           (f" · due: {c['deadline']}" if c.get("deadline") else "") + f" _({c['confidence']})_\n    - “{c['source_quote']}”"
           for c in com["commitments_by_me"]] or ["_none_"]
    md += ["", "## Owed to me"]
    md += [f"- [ ] {c['task']}" + (f" ← {c['owed_by']}" if c.get("owed_by") else "") +
           (f" · due: {c['deadline']}" if c.get("deadline") else "") + f" _({c['confidence']})_\n    - “{c['source_quote']}”"
           for c in com["commitments_owed_to_me"]] or ["_none_"]
    md += ["", "## Decisions"] + [f"- {d['decision']} — {d['context']}" for d in com.get("decisions_made", [])]
    (out / "commitments.md").write_text("\n".join(md) + "\n")

    # 2. per-block summaries + category (same pass A as the pipeline), then 13.2 daily debrief
    print("── 13.3 categorising blocks …", file=sys.stderr)
    blocks = segment_blocks(utts)
    cats, rows = [], []
    for b in blocks:
        s = extract.pass_summary(extract.fmt_transcript(as_transcript(b), meta), "test")
        start, end = b[0]["t"], b[-1]["t"]
        cats.append((s["category"], start, end, len(b)))
        clock = f"{start // 3600:02d}:{start % 3600 // 60:02d}" if start is not None else f"block {len(rows) + 1}"
        rows.append(f"[{clock}] ({s['category']}) {s['summary']}")
    print("── 13.2 daily summary …", file=sys.stderr)
    summary = llm.chat_text(SUMMARY_SYS, "\n".join(rows))
    summary = "\n".join(l for l in summary.splitlines() if not l.startswith("# ")).strip()
    (out / "summary.md").write_text("# Daily summary (13.2)\n\n" + summary + "\n")

    # 3. time breakdown (13.3)
    timed = all(u["t"] is not None for u in utts)
    tmd = ["# Time in conversation (13.3)", "",
           "> Captured conversation only — not a full time audit.", ""]
    if timed:
        mins = defaultdict(float)
        for i, (cat, st, en, n) in enumerate(cats):
            nxt = cats[i + 1][1] if i + 1 < len(cats) else None
            dur = ((en - st) if en and st is not None else 0) + 30   # last utterance ≈ 30 s
            if nxt is not None:
                dur = min(dur, nxt - st)
            mins[cat] += dur / 60
        total = sum(mins.values())
        tmd += [f"**Estimated total:** {total:.0f} min", "", "| Category | Min | |", "|---|---:|---|"]
        mx = max(mins.values()) or 1
        tmd += [f"| {c} | {m:.0f} | {'█' * max(1, int(12 * m / mx))} |" for c, m in sorted(mins.items(), key=lambda x: -x[1])]
    else:
        cnt = Counter(c for c, *_ in cats)
        tmd += ["**Duration isn't available for this test** — the transcript has no timestamps, so this shows how many "
                "blocks fell in each category, not minutes.", "", "| Category | Blocks |", "|---|---:|"]
        tmd += [f"| {c} | {n} |" for c, n in cnt.most_common()]
    (out / "time.md").write_text("\n".join(tmd) + "\n")

    for f in ("commitments.md", "summary.md", "time.md"):
        print("\n" + (out / f).read_text())
    print(f"\n✓ {len(utts)} utterances, {len(blocks)} blocks, {time.time() - t0:.0f}s, model {config.cfg()['llm']['model']}"
          f"\n  outputs: {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
