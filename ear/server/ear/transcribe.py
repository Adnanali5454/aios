"""ffmpeg -> 16 kHz WAV -> whisper.cpp (Silero VAD) -> transcript dict, plus the F5 quality gate.

Hallucination controls (brief §10), mapped to whisper.cpp flags:
  --vad + Silero model         only speech reaches the decoder
  -nth 0.6                     no-speech threshold (rerun: 0.8)
  -tpi 0.2 (fallback ON)       rising temperature schedule 0.0, 0.2, 0.4 ... on decode failure
  -mc 0                        condition_on_previous_text = false (no cascading loops)
  -et 2.4                      entropy threshold == whisper.cpp's compression_ratio_threshold analogue
  -lpt -1.0                    logprob threshold for decode fallback
Never a `.en` model — Hinglish must survive.
"""
from __future__ import annotations
import json, math, re, subprocess, tempfile, zlib
from collections import Counter
from pathlib import Path
from . import config

SPECIAL = re.compile(r"^\s*(\[_|<\|)")


def probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)],
                         capture_output=True, text=True, errors="replace", timeout=60)
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise RuntimeError(f"ffprobe could not read duration: {out.stderr.strip()[:300]}")


def to_wav(src: Path, workdir: Path) -> Path:
    dst = workdir / "audio16k.wav"
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        "-i", str(src), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)],
                       capture_output=True, text=True, errors="replace", timeout=1800)
    if r.returncode != 0 or not dst.exists():
        raise RuntimeError(f"ffmpeg failed: {r.stderr.strip()[:500]}")
    return dst


def run_whisper(wav: Path, language: str | None = None, rerun: bool = False, vad: bool = True,
                model_key: str | None = None) -> dict:
    """rerun=True: stricter decoding (beam search etc.). model_key picks the model explicitly (default: rerun_model
    for reruns) — the Hinglish model re-run with beam search keeps romanised output instead of switching scripts."""
    w = config.cfg()["whisper"]
    lang = language or w["language"]
    model = config.whisper_model(model_key or ("rerun_model" if rerun else "model"))
    if not model.exists():
        raise RuntimeError(f"whisper model missing: {model}")
    vad_model = config.whisper_model("vad_model")
    outbase = wav.parent / ("whisper_rerun" if rerun else "whisper")
    nth = w["rerun"]["no_speech_threshold"] if rerun else w["no_speech_threshold"]
    cmd = [w["binary"], "-m", str(model), "-f", str(wav), "-l", lang, "-t", str(w["threads"]),
           "-oj", "-ojf", "-of", str(outbase), "-np",
           *(["--vad", "-vm", str(vad_model), "-vp", "200"] if vad else []),
           "-nth", str(nth), "-et", str(w["entropy_threshold"]), "-lpt", str(w["logprob_threshold"]),
           "-tpi", str(w["rerun"]["temperature_inc"] if rerun else w["temperature_inc"]),
           "-mc", str(w["max_context"])]
    if rerun:
        cmd += ["-bs", str(w["rerun"]["beam_size"])]
    from . import vocab
    prompt = vocab.whisper_prompt()
    if prompt:
        cmd += ["--prompt", prompt]                 # bias decoding toward the user's names and jargon
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=7200)
    jf = outbase.with_suffix(".json")
    if r.returncode != 0 or not jf.exists():
        raise RuntimeError(f"whisper-cli failed rc={r.returncode}: {r.stderr.strip()[-800:]}")
    raw = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
    out = normalise(raw, model.name, lang)
    if prompt:                                      # Whisper sometimes recites its prompt over silence: drop those
        pw = {re.sub(r"[^a-z]", "", t.lower()) for t in prompt.replace(".", "").split(", ")}
        def recited(t):
            ws = [re.sub(r"[^a-z]", "", x.lower()) for x in t.split() if re.sub(r"[^a-z]", "", x.lower())]
            return len(ws) >= 3 and sum(x in pw for x in ws) / len(ws) >= 0.6
        segs = [x for x in out["segments"] if not recited(x.get("text", ""))]
        if len(segs) != len(out["segments"]):
            out = {**out, "segments": segs, "text": " ".join(x["text"] for x in segs).strip(),
                   "dropped_prompt_echo": len(out["segments"]) - len(segs)}
    return out


def normalise(raw: dict, model_name: str, requested_lang: str) -> dict:
    segs = []
    for s in raw.get("transcription", []):
        text = (s.get("text") or "").strip()
        toks = [t for t in s.get("tokens", []) if not SPECIAL.match(t.get("text", ""))]
        probs = [max(float(t.get("p", 0.0)), 1e-6) for t in toks]
        segs.append({
            "start": s["offsets"]["from"] / 1000.0,
            "end": s["offsets"]["to"] / 1000.0,
            "text": text,
            "avg_logprob": (sum(math.log(p) for p in probs) / len(probs)) if probs else None,
            "n_tokens": len(probs),
            "speaker": None,
        })
    segs = [s for s in segs if s["text"] and _norm(s["text"]) not in ("nan", "")]   # Prime emits "nan" on noise
    return {
        "model": model_name,
        "language_requested": requested_lang,
        "language": (raw.get("result") or {}).get("language") or requested_lang,
        "segments": segs,
        "text": " ".join(s["text"] for s in segs).strip(),
    }


# ---------------------------------------------------------------- F5 quality gate
def _norm(t: str) -> str:
    return re.sub(r"[^\w\s]", "", t.lower()).strip()


def _bad_segment(sg: dict, min_lp: float) -> str | None:
    """Why ONE segment is garbage (None if it looks like real speech)."""
    t = sg.get("text") or ""
    nw = [_norm(w) for w in t.split() if _norm(w)]
    if not nw:
        return "empty"
    if _hallucinated(t):
        return "hallucination"
    for n in (1, 2):                                        # "haan haan haan haan", "kar do kar do kar do …"
        run, best = 1, 1
        for i in range(n, len(nw) - n + 1, n):
            run = run + 1 if nw[i:i + n] == nw[i - n:i] else 1
            best = max(best, run)
        if best >= 5:
            return f"loop {n}-word x{best}"
    if len(nw) >= 12:
        g4 = [tuple(nw[i:i + 4]) for i in range(len(nw) - 3)]
        if 1 - len(set(g4)) / len(g4) > 0.5:
            return "loop 4-gram"
    lp = sg.get("avg_logprob")
    if lp is not None and lp < min_lp - 0.4:
        return f"very_low_confidence {lp:.2f}"
    return None


def salvage(tr: dict, audio_duration: float, wall_span: float | None) -> tuple[dict, dict] | None:
    """A failed transcript is usually mostly fine with a few garbage lines (a loop, a hallucination). Drop only those
    lines (and repeats of the same line beyond two in a row), re-gate what is left, keep it if it passes.
    Before 2026-09-26 the whole chunk was rejected: 52 chunks / 3.6 h in three days."""
    q = config.cfg()["quality_gate"]
    keep, dropped, prev, same = [], [], None, 0
    for sg in tr.get("segments", []):
        why = _bad_segment(sg, q["min_avg_logprob"])
        key = _norm(sg.get("text") or "")
        same = same + 1 if key and key == prev else 0
        prev = key
        if not why and same >= 2:
            why = "repeated line"
        if why:
            dropped.append(why)
        else:
            keep.append(sg)
    if not dropped or len(keep) < 2 or sum(len(x["text"].split()) for x in keep) < 8:
        return None
    tr2 = {**tr, "segments": keep, "text": " ".join(x["text"] for x in keep).strip(),
           "salvaged": {"dropped_lines": len(dropped), "kept_lines": len(keep), "why": dict(Counter(dropped))}}
    g2 = gate(tr2, audio_duration, wall_span)
    return (tr2, g2) if g2["ok"] else None


def gate(tr: dict, audio_duration: float, wall_span: float | None) -> dict:
    """Returns {"ok": bool, "reasons": [...], "metrics": {...}}. Every check must pass."""
    q = config.cfg()["quality_gate"]
    reasons, m = [], {}
    text = tr["text"]
    segs = tr["segments"]
    words = text.split()
    m["words"] = len(words)
    m["audio_duration_s"] = round(audio_duration, 2)

    if not text or not segs or not re.search(r"\w", text):      # "," / "..." is not speech
        return {"ok": False, "reasons": ["empty_transcript"], "metrics": m}

    # confidence
    total_tok = sum(s["n_tokens"] for s in segs if s["avg_logprob"] is not None)
    if total_tok:
        m["avg_logprob"] = round(sum(s["avg_logprob"] * s["n_tokens"] for s in segs
                                     if s["avg_logprob"] is not None) / total_tok, 3)
        if m["avg_logprob"] < q["min_avg_logprob"]:
            reasons.append(f"low_confidence avg_logprob={m['avg_logprob']}")

    # compression ratio (repetitive garbage compresses extremely well)
    # Whisper applies this per ~30 s decode window; over a long transcript zlib naturally compresses better,
    # so a whole-text ratio false-flags normal speech (a clean 120 s chunk scored 2.46).
    def _cr(t: str) -> float:
        bb = t.encode("utf-8")
        return len(bb) / max(1, len(zlib.compress(bb)))
    windows, cur = [], ""
    for sg in segs:
        cur = (cur + " " + sg["text"]).strip()
        if len(cur) >= 400:
            windows.append(cur); cur = ""
    if cur:
        windows.append(cur)
    crs = [_cr(w) for w in windows if len(w.encode("utf-8")) > 200]
    m["compression_ratio"] = round(max(crs), 2) if crs else round(_cr(text), 2)
    cr_high = bool(crs and m["compression_ratio"] > q["max_compression_ratio"])

    # repetition / looping
    nw = [_norm(w) for w in words if _norm(w)]
    grams = [tuple(nw[i:i + 4]) for i in range(max(0, len(nw) - 3))]
    if len(grams) >= 20:
        m["repeat_4gram_share"] = round(1 - len(set(grams)) / len(grams), 3)
        if m["repeat_4gram_share"] > q["max_repeat_ngram_share"]:
            reasons.append(f"looping repeat_4gram_share={m['repeat_4gram_share']}")
    # short loops the 4-gram check can't see ("कर दो कर दो कर दो कर दो")
    for n in (1, 2):
        run, best = 1, 1
        for i in range(n, len(nw) - n + 1, n):
            run = run + 1 if nw[i:i + n] == nw[i - n:i] else 1
            best = max(best, run)
        if best >= (4 if audio_duration < 30 else 8):          # "haan haan haan" is normal in a long conversation
            reasons.append(f"looping_short {n}-word x{best}")
            break
    # a high compression ratio alone is normal for long Hinglish talk (clean chunks scored 2.6-2.8); it only counts
    # together with real looping evidence, or when it is extreme
    looping = any(r.startswith("looping") for r in reasons)
    if cr_high and (looping or m["compression_ratio"] > q.get("max_compression_ratio_alone", 3.4)):
        reasons.append(f"compression_ratio={m['compression_ratio']}")
    seg_counts = Counter(_norm(s["text"]) for s in segs if len(_norm(s["text"])) > 3)
    if seg_counts:
        top, n = seg_counts.most_common(1)[0]
        m["max_segment_repeats"] = n
        if n > max(q["max_same_segment_repeats"], int(audio_duration // 60)):   # a phrase repeated over 5 min is real speech
            reasons.append(f"segment_repeated_{n}x: {top[:60]!r}")

    # stock hallucination phrases dominating a short transcript
    low = _norm(text)
    hits = [p for p in q["stock_phrases"] if p in low]
    if hits and len(words) < 25:
        reasons.append(f"stock_phrase {hits}")

    # speaking rate
    speech = sum(max(0.0, s["end"] - s["start"]) for s in segs)
    m["speech_duration_s"] = round(speech, 2)
    if speech >= 10:
        m["wpm"] = round(len(words) / (speech / 60), 1)
        if m["wpm"] > q["wpm_max"]:                 # too FAST = invented text. Too slow is just timestamps over silence.
            reasons.append(f"wpm_out_of_range {m['wpm']}")

    # duration agreement: transcript must lie inside the audio; audio must fit the chunk window
    tol = q["duration_tolerance_s"]
    last_end = max(s["end"] for s in segs)
    m["last_segment_end_s"] = round(last_end, 2)
    if last_end > audio_duration + tol:
        reasons.append(f"timestamps_beyond_audio {last_end:.1f}>{audio_duration:.1f}")
    if wall_span is not None:
        m["wall_span_s"] = round(wall_span, 2)
        if audio_duration > wall_span + tol:
            reasons.append(f"audio_longer_than_chunk_window {audio_duration:.1f}>{wall_span:.1f}")

    return {"ok": not reasons, "reasons": reasons, "metrics": m}


HALLUCINATION = re.compile(
    r"(subscribe|सब्सक्राइब|thanks? for watching|like (and|&) subscribe|please like|मेरे चैनल|चैनल को|"
    r"amara\.org|subtitles by|transcribed by|www\.|\.com\b)", re.I)


def _hallucinated(text: str) -> bool:
    """Whisper's stock hallucinations on quiet/echo audio. Drop a segment when they make up most of it."""
    hits = HALLUCINATION.findall(text or "")
    words = len((text or "").split())
    return bool(hits) and (len(hits) * 3 >= words or words <= 6)


def _trim_tail(tr: dict, dur: float) -> dict:
    """Segments that start after the audio ends are invented (Whisper keeps 'talking' past the end without VAD),
    and stock hallucinations ('subscribe…') appear on faint audio. Drop both; counts are kept for the record."""
    halluc = [x for x in tr["segments"] if _hallucinated(x.get("text", ""))]
    if halluc:
        tr = {**tr, "segments": [x for x in tr["segments"] if x not in halluc], "dropped_hallucinations": len(halluc)}
        tr["text"] = " ".join(x["text"] for x in tr["segments"]).strip()
    keep = [x for x in tr["segments"] if x["start"] < dur - 0.2]
    for x in keep:
        x["end"] = min(x["end"], dur)
    if len(keep) != len(tr["segments"]):
        tr = {**tr, "segments": keep, "text": " ".join(x["text"] for x in keep).strip(),
              "dropped_tail_segments": len(tr["segments"]) - len(keep)}
    return tr


def transcribe_with_gate(src: Path, wall_span: float | None, language: str | None = None, vad: bool = True) -> dict:
    """Full F5 flow: turbo -> gate; on fail rerun once with large-v3 + stricter settings -> gate.
    Returns {"ok", "transcript", "gate", "attempts": [...], "audio_duration_s"}."""
    with tempfile.TemporaryDirectory(prefix="ear-") as td:
        wav = to_wav(src, Path(td))
        dur = probe_duration(wav)
        attempts = []
        allowed = config.cfg()["whisper"].get("allowed_languages", ["en", "hi", "ur"])
        language = language or (None if config.cfg()["whisper"]["language"] == "auto" else config.cfg()["whisper"]["language"])
        if not language and dur < 30:
            # whisper.cpp auto-detect is non-deterministic on short clips (the same 5 s clip came back pt, then en).
            # Decode as English and as Hindi; keep the one that passes the gate with higher confidence. Hindi must
            # win by a margin: forced Hindi on English speech tends to loop ("कर दो कर दो …").
            cands = []
            for lg in ("en", "hi"):
                try:
                    t = _trim_tail(run_whisper(wav, language=lg, rerun=False, vad=vad), dur)
                    cands.append((t, gate(t, dur, wall_span)))
                except Exception:
                    pass
            def score(tg):
                t, g = tg
                return (1 if g["ok"] else 0, (g["metrics"].get("avg_logprob") or -99) + (0 if t["language"] == "en" else -0.15))
            tr = max(cands, key=score)[0] if cands else run_whisper(wav, language=language, rerun=False, vad=vad)
            tr["language_mode"] = "short-clip en/hi pick"
        else:
            tr = run_whisper(wav, language=language, rerun=False, vad=vad)
            if not language and tr["segments"] and tr["language"] not in allowed:
                cands = [tr]
                for lg in ("en", "hi"):
                    try:
                        cands.append(run_whisper(wav, language=lg, rerun=False, vad=vad))
                    except Exception:
                        pass
                def conf(t):
                    n = sum(s["n_tokens"] for s in t["segments"] if s["avg_logprob"] is not None)
                    return (sum(s["avg_logprob"] * s["n_tokens"] for s in t["segments"] if s["avg_logprob"] is not None) / n) if n else -99
                best = max(cands[1:] or cands, key=conf)
                best["language_autodetected"] = tr["language"]
                tr = best
        tr = _trim_tail(tr, dur)
        g = gate(tr, dur, wall_span)
        attempts.append({"model": tr["model"], "gate": g})
        if not g["ok"] and tr["segments"] and g["reasons"] != ["empty_transcript"]:
            sv = salvage(tr, dur, wall_span)           # cheap first: drop the garbage lines before any slow re-run
            if sv:
                attempts.append({"model": tr.get("model"), "salvaged": sv[0]["salvaged"], "original_reasons": g["reasons"]})
                tr, g = sv
        if not g["ok"] and g["reasons"] != ["empty_transcript"] or (not g["ok"] and dur > 20):
            # Rerun. In romanised-Hinglish mode (language: en with the Hinglish model) first retry the SAME model with
            # beam search, so the output stays in the same script; only then fall back to large-v3 (auto language,
            # which writes Hindi in Devanagari and breaks echo matching / search). A silent short clip is not re-run.
            wcfg = config.cfg()["whisper"]
            if wcfg.get("language") == "en" and "hinglish" in str(wcfg.get("model", "")).lower():
                try:
                    trp = _trim_tail(run_whisper(wav, language="en", rerun=True, vad=vad, model_key="model"), dur)
                    gp = gate(trp, dur, wall_span)
                    attempts.append({"model": trp["model"] + " (beam)", "gate": gp})
                    if gp["ok"]:
                        tr, g = trp, gp
                except Exception as e:
                    attempts.append({"model": "hinglish-beam", "error": str(e)[:300]})
        if not g["ok"] and g["reasons"] != ["empty_transcript"] or (not g["ok"] and dur > 20):
            try:
                tr2 = run_whisper(wav, language=(tr["language"] if tr.get("language_mode") else "auto"), rerun=True, vad=vad)
                tr2 = _trim_tail(tr2, dur)
                g2 = gate(tr2, dur, wall_span)
                attempts.append({"model": tr2["model"], "gate": g2})
                if g2["ok"]:
                    tr, g = tr2, g2
            except Exception as e:
                attempts.append({"model": "rerun", "error": str(e)[:300]})
        if not g["ok"] and not language and tr["segments"]:
            # Last try: the other language. Hindi/Urdu at home decoded as English (or vice versa) looks like looping
            # nonsense; decoding in the right language usually fixes it.
            other = "hi" if tr.get("language") == "en" else "en"
            try:
                tr3 = run_whisper(wav, language=other, rerun=False, vad=vad)
                tr3 = _trim_tail(tr3, dur)
                g3 = gate(tr3, dur, wall_span)
                attempts.append({"model": tr3["model"], "language": other, "gate": g3})
                if g3["ok"]:
                    tr, g = tr3, g3
            except Exception as e:
                attempts.append({"model": "language-flip", "error": str(e)[:300]})
        if not g["ok"] and tr["segments"] and g["reasons"] != ["empty_transcript"]:
            sv = salvage(tr, dur, wall_span)           # keep the good lines instead of rejecting the whole chunk
            if sv:
                attempts.append({"model": tr.get("model"), "salvaged": sv[0]["salvaged"], "original_reasons": g["reasons"]})
                tr, g = sv
        no_speech = (not g["ok"]) and dur < 20 and (g["reasons"] == ["empty_transcript"] or
                                                   g["metrics"].get("words", 0) <= 3)   # unintelligible blip
        return {"ok": g["ok"], "no_speech": no_speech, "transcript": tr, "gate": g, "attempts": attempts,
                "audio_duration_s": dur}


# ---------------------------------------------------------------- two-channel meetings (AIOS Ear for Mac)
def _split_channels(src: Path, workdir: Path) -> tuple[Path, Path]:
    out = []
    for i, name in ((0, "mic"), (1, "sys")):
        dst = workdir / f"{name}.wav"
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-af", f"pan=mono|c0=c{i}",
                            "-ar", "16000", "-c:a", "pcm_s16le", str(dst)], capture_output=True, text=True, errors="replace", timeout=1800)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg channel split failed: {r.stderr[:300]}")
        out.append(dst)
    return out[0], out[1]


def _similar(a: str, b: str) -> float:
    import difflib
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _channel_regions(wav: Path, workdir: Path, tag: str, wall_span, language, identify: bool = False, model: str | None = None):
    """Speech regions from pyannote segmentation -> concatenated speech-only wav (known offsets) -> whisper without its
    own VAD -> segments mapped back to real time. (whisper.cpp 1.8.4's --vad drops silence without re-mapping
    timestamps, which scrambles the order when two channels are merged.)"""
    import numpy as np, soundfile as sf
    from . import diarize
    audio, sr = sf.read(str(wav), dtype="float32")
    res = diarize.analyze_isolated(wav, identify=identify, model=model) if len(audio) > sr else None
    turns = sorted((a, b) for a, b, _ in (res or {}).get("turns", []))
    regions = []
    for a, b in turns:
        a, b = max(0.0, a - 0.2), min(len(audio) / sr, b + 0.2)
        if regions and a - regions[-1][1] < 0.5:
            regions[-1][1] = max(regions[-1][1], b)
        else:
            regions.append([a, b])
    if not regions:
        return None, [], res
    gap = np.zeros(int(0.4 * sr), dtype=np.float32)
    parts, table, pos = [], [], 0.0
    for a, b in regions:
        seg = audio[int(a * sr):int(b * sr)]
        table.append((pos, a, len(seg) / sr))
        parts += [seg, gap]
        pos += len(seg) / sr + len(gap) / sr
    cat = workdir / f"{tag}-speech.wav"
    sf.write(str(cat), np.concatenate(parts), sr)
    tres = transcribe_with_gate(cat, None, language, vad=False)

    # Whisper's segment boundaries are coarse (prev end == next start), so assign each segment to the speech region
    # it overlaps most, then place it inside that region's real-time span.
    for sg in tres["transcript"]["segments"]:
        st, en = sg["start"], max(sg["start"], sg["end"])
        c0, r0, ln = max(table, key=lambda row: min(en, row[0] + row[2]) - max(st, row[0]))
        sg["start"] = round(r0 + min(max(0.0, st - c0), ln), 2)
        sg["end"] = round(r0 + min(max(0.0, en - c0), ln), 2)
    return tres, regions, res


def max_volume_db(path: Path) -> float | None:
    """Peak level of a recording (ffmpeg volumedetect). Pure digital silence is about -91 dB."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, errors="replace", timeout=600)
    m = re.findall(r"max_volume: (-?[\d.]+) dB", r.stderr)
    return float(m[-1]) if m else None


def _covered(text: str, other: str) -> float:
    """Share of `text`'s words that also occur in `other`."""
    mw = _norm(text).split()
    ow = set(_norm(other).split())
    return sum(w in ow for w in mw) / max(1, len(mw))


MIC_CLEARLY_NOT_OWNER = 0.40    # CAM++ scale: the user's own laptop-mic lines 0.49-0.69; below this it is someone else


def _envelope(x, a: float, b: float, hop: int = 160):
    import numpy as np
    seg = x[int(max(0.0, a) * 16000):int(max(0.0, b) * 16000)]
    n = len(seg) // hop
    return np.log(np.sqrt((seg[:n * hop].reshape(n, hop) ** 2).mean(1)) + 1e-5) if n else np.zeros(0)


def _same_audio(m, s, a: float, b: float, maxlag: float = 1.5) -> float:
    """Best envelope correlation between the mic and system channels over +/- maxlag seconds. ~0.9 when both channels
    carry the same speech (echo through the speakers, or everyone in one office each on the call from their laptop)."""
    import numpy as np
    em = _envelope(m, a, b)
    best = -1.0
    for lag in range(-int(maxlag * 100), int(maxlag * 100) + 1, 2):
        es = _envelope(s, a - lag / 100, b - lag / 100)
        n = min(len(em), len(es))
        if n < 50:
            continue
        x, y = em[:n] - em[:n].mean(), es[:n] - es[:n].mean()
        best = max(best, float((x * y).sum() / (np.sqrt((x * x).sum() * (y * y).sum()) + 1e-9)))
    return best


DUP_CORR = 0.8     # 2026-09-24 office stand-up: duplicated lines 0.85-0.96, genuinely separate speech 0.05-0.15


def _dedupe_channels(micw: Path, sysw: Path, mic_segs: list[dict], sys_segs: list[dict]) -> tuple[list, list, int]:
    """When a mic line and the system channel carry the SAME audio, keep one copy: the user's own line (voice-ID said
    The user) wins over its copy on the call; anyone else's mic copy is dropped (the call copy is cleaner and is
    identified per line). Script-independent, unlike text matching (large-v3 may write Devanagari)."""
    import soundfile as sf
    try:
        m = sf.read(str(micw), dtype="float32")[0]
        s = sf.read(str(sysw), dtype="float32")[0]
    except Exception:
        return mic_segs, sys_segs, 0
    keep_mic, drop_sys, dups = [], set(), 0
    for x in mic_segs:
        near = [i for i, y in enumerate(sys_segs) if y["start"] - 1.5 < x["end"] and y["end"] + 1.5 > x["start"]]
        if not near or x["end"] - x["start"] < 1.0 or _same_audio(m, s, x["start"], x["end"]) < DUP_CORR:
            keep_mic.append(x)
            continue
        dups += 1
        if x.get("speaker") == "Me" and (x.get("voice_id") or {}).get("who") == "Me":
            keep_mic.append(x)                  # Your own words: drop the copy that came back through the call
            for i in near:
                y = sys_segs[i]
                if min(x["end"], y["end"]) - max(x["start"], y["start"]) > 0.5 * (y["end"] - y["start"]):
                    drop_sys.add(i)
    return keep_mic, [y for i, y in enumerate(sys_segs) if i not in drop_sys], dups


def _verify_mic_voices(mic: Path, mic_segs: list[dict], mic_an: dict | None) -> tuple[list[dict], dict, int]:
    """The laptop mic is not only the user: it hears the meeting through the speakers (echo) and people in the room.
    Each mic line is checked against the user's voiceprint; clearly-other voices become 'Room speaker X' (or the
    recognised person's name), and other-voice lines that repeat the remote side are dropped as echo."""
    from . import diarize
    names = {int(k): v for k, v in ((mic_an or {}).get("names") or {}).items()}
    labels = {k: (v if v == "Me" or not v.startswith("Speaker ") else "Room speaker " + v.split()[-1]) for k, v in names.items()}
    scores = diarize.score_spans_isolated(mic, [(x["start"], x["end"]) for x in mic_segs], model=diarize.MEETING_TAG) if mic_segs else []
    scores = scores or [None] * len(mic_segs)
    out, echo = [], 0
    for x, sc in zip(mic_segs, scores):
        best, ov = None, 0.0
        for a, b, k in (mic_an or {}).get("turns", []):
            o = min(b, x["end"]) - max(a, x["start"])
            if o > ov:
                best, ov = k, o
        clab = labels.get(best)
        who = (sc or {}).get("who")
        if who == "Me":
            lab = "Me"
        elif who:                                 # a known person sitting near the laptop (e.g. a colleague)
            lab = who
        elif sc is not None and sc["owner"] < MIC_CLEARLY_NOT_OWNER:
            lab = clab if clab and clab != "Me" else "Room speaker"
        else:                                     # unsure, or too short to score: follow the voice cluster
            lab = clab or "Me"
            if lab == "Me" and sc is not None:
                x["mixed_voices"] = True          # partly the user, partly someone else
        x["voice_score"] = (sc or {}).get("owner")
        x["voice_id"] = sc
        near = x.pop("_near", "")
        # a mic line can be part echo (the remote side through the speakers) and part the user: drop echoed sentences
        sents = [t.strip() for t in re.split(r"(?<=[.?!])\s+", x["text"]) if t.strip()]
        keep = [t for t in sents if not (len(_norm(t).split()) >= 4 and _covered(t, near) >= 0.75)]
        if not keep:
            echo += 1
            continue
        if len(keep) < len(sents):
            x["text"] = " ".join(keep)
            x["echo_trimmed"] = True
            if lab.startswith("Room speaker") and sc is not None and sc["owner"] >= MIC_CLEARLY_NOT_OWNER:
                lab, x["mixed_voices"] = "Me", True      # the non-echo remainder is the user's
        elif lab != "Me" and _covered(x["text"], near) >= 0.4:
            echo += 1                             # another voice repeating what the remote side said = echo
            continue
        x["speaker"] = lab
        x["ch"] = "mic"
        out.append(x)
    return out, labels, echo


def transcribe_meeting(src: Path, wall_span: float | None, language: str | None = None) -> dict:
    """L = the user's mic, R = everyone else (system audio). Each channel is transcribed and gated on its own; the mic
    channel is labelled 'Me', the system channel is diarized (Speaker A/B…). Mic segments that duplicate what came
    through the speakers (echo, no headphones) are dropped."""
    from . import diarize
    with tempfile.TemporaryDirectory(prefix="ear-meet-") as td:
        mic, sysw = _split_channels(src, Path(td))
        empty_res = lambda: {"ok": False, "no_speech": True, "transcript": {"segments": [], "text": "", "model": "", "language": "en"},
                             "gate": {"ok": False, "reasons": ["empty_transcript"], "metrics": {"words": 0}},
                             "audio_duration_s": probe_duration(mic)}
        rm, _, mic_an = _channel_regions(mic, Path(td), "mic", wall_span, language, identify=True, model=diarize.MEETING_TAG)
        rm = rm or empty_res()
        rs, _, sys_an = _channel_regions(sysw, Path(td), "sys", wall_span, language, identify=True, model=diarize.MEETING_TAG)
        rs = rs or empty_res()
        rm["audio_duration_s"] = rs["audio_duration_s"] = probe_duration(mic)
        doc_sys = {"segments": rs["transcript"]["segments"]}
        names = {int(k): v for k, v in ((sys_an or {}).get("names") or {}).items()}
        for sg in doc_sys["segments"]:                  # label from the same analysis that found the regions
            best, ov = None, 0.0
            for a, b, k in (sys_an or {}).get("turns", []):
                o = min(b, sg["end"]) - max(a, sg["start"])
                if o > ov:
                    best, ov = k, o
            sg["speaker"] = names.get(best, "Other") if best is not None else "Other"
        sys_segs = [{**s, "ch": "sys"} for s in doc_sys["segments"] if s.get("speaker") != "Me"]   # own voice leaking via speakers
        # one voice cluster can hold several remote people (they share one Teams/Meet audio stream): identify each
        # line on its own against known people; a confident per-line match overrides the cluster's label
        ids = diarize.score_spans_isolated(sysw, [(x["start"], x["end"]) for x in sys_segs], model=diarize.MEETING_TAG) if sys_segs else []
        for x, sc in zip(sys_segs, ids or []):
            if sc and sc.get("who") and sc["who"] != "Me" and sc["who"] != x.get("speaker"):
                x["cluster_label"], x["speaker"], x["line_id"] = x.get("speaker"), sc["who"], True
        for s in sys_segs:
            if not s.get("speaker") or s["speaker"] == "Me":
                s["speaker"] = "Other"
        mic_segs = []
        def _covered(mic_text: str, other: str) -> float:
            mw = _norm(mic_text).split()
            ow = set(_norm(other).split())
            return sum(w in ow for w in mw) / max(1, len(mw))
        for s in rm["transcript"]["segments"]:
            # echo = the other side coming back through the speakers: most of the mic line's words appear in what
            # the system channel said around the same time (segments can span several sentences, so use ±20 s)
            near = " ".join(o["text"] for o in sys_segs if o["start"] - 20 <= s["start"] <= o["end"] + 20)
            echo = len(_norm(s["text"]).split()) >= 3 and (_covered(s["text"], near) >= 0.7 or _similar(near, s["text"]) > 0.6)
            if not echo:
                mic_segs.append({**s, "speaker": "Me", "_near": near})
        mic_segs, mic_labels, echo_voice = _verify_mic_voices(mic, mic_segs, mic_an)
        mic_segs, sys_segs, dup_audio = _dedupe_channels(mic, sysw, mic_segs, sys_segs)
        segs = sorted(mic_segs + sys_segs, key=lambda x: x["start"])
        tr = {"model": rm["transcript"]["model"], "language": rm["transcript"]["language"] if mic_segs else rs["transcript"]["language"],
              "language_requested": language or "auto", "segments": segs, "text": " ".join(s["text"] for s in segs),
              "channels": {"mic": {"ok": rm["ok"], "no_speech": rm.get("no_speech"), "reasons": rm["gate"]["reasons"]},
                           "sys": {"ok": rs["ok"], "no_speech": rs.get("no_speech"), "reasons": rs["gate"]["reasons"]}},
              "speakers": {"labels": sorted({s["speaker"] for s in segs}), "method": "two-channel",
                           "embeddings": {**{names.get(int(k), f"spk{k}"): v for k, v in ((sys_an or {}).get("embeddings") or {}).items()},
                                          **{mic_labels[int(k)]: v for k, v in ((mic_an or {}).get("embeddings") or {}).items()
                                             if int(k) in mic_labels and mic_labels[int(k)] != "Me"}},
                           "emb_model": (sys_an or mic_an or {}).get("emb_model"),
                           "mic_voice_check": {"room_lines": sum(1 for x in mic_segs if x["speaker"] != "Me"),
                                               "same_audio_duplicates": dup_audio,
                                               "echo_dropped_by_voice": echo_voice}},
              "diarized": True}
        empty = lambda r: r["gate"]["reasons"] == ["empty_transcript"] or r.get("no_speech")
        bad = [n for n, r in (("mic", rm), ("sys", rs)) if not r["ok"] and not empty(r)]
        ok = bool(segs) and not bad
        metrics = {"words": len(tr["text"].split()), "audio_duration_s": rm["audio_duration_s"],
                   "speech_duration_s": round(sum(s["end"] - s["start"] for s in segs), 2), "echo_dropped": len(rm["transcript"]["segments"]) - len(mic_segs)}
        return {"ok": ok, "no_speech": not segs and not bad, "transcript": tr, "audio_duration_s": rm["audio_duration_s"],
                "gate": {"ok": ok, "reasons": [f"{n}: {'; '.join(r['gate']['reasons'])}" for n, r in (("mic", rm), ("sys", rs)) if n in bad] or ([] if segs else ["empty_transcript"]),
                         "metrics": metrics},
                "attempts": [{"channel": "mic", **{k: rm[k] for k in ("ok",)}}, {"channel": "sys", "ok": rs["ok"]}]}
