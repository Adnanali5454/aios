"""Speaker labels (F14) with sherpa-onnx: pyannote-segmentation-3.0 (ONNX) + WeSpeaker ResNet34 embeddings.

  - Cluster speakers per chunk.
  - Compare each cluster's centroid to the user's enrolled voiceprint (Capture-Private/db/owner_voiceprint.npy).
    Above threshold -> "Me". Everyone else -> "Speaker A/B/..." (never a guessed name).
  - Whisper segments get the speaker with the largest time overlap.

Enroll once with 3-5 min of clean speech:  ear-admin enroll <file.m4a> [more files...]
"""
from __future__ import annotations
import subprocess, tempfile
from pathlib import Path
import numpy as np
import sherpa_onnx
import soundfile as sf
from . import config

MODELS = Path("/Volumes/Vault/models/diarize")
SEG = MODELS / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
LEGACY_TAG = "wespeaker_en_voxceleb_resnet34_LM"            # embeddings stored before 2026-09-24 carry no tag
_SID = config.cfg().get("speaker_id", {})
PHONE_TAG = _SID.get("embedding_model", LEGACY_TAG)
MEETING_TAG = _SID.get("meeting_embedding_model", PHONE_TAG)
MODEL_TAG = EMB = PERSON_THRESHOLD = PERSON_MARGIN = MATCH_THRESHOLD = CLUSTER_THRESHOLD = None


def use(tag: str | None = None):
    """Select the voice model (and its tuned thresholds) for this process. Call before any embedding work."""
    global MODEL_TAG, EMB, PERSON_THRESHOLD, PERSON_MARGIN, MATCH_THRESHOLD, CLUSTER_THRESHOLD, _diar, _ext
    tag = tag or PHONE_TAG
    if tag == MODEL_TAG:
        return
    prof = (_SID.get("models") or {}).get(tag, {})
    MODEL_TAG, EMB = tag, MODELS / f"{tag}.onnx"
    MATCH_THRESHOLD = prof.get("match_threshold", _SID.get("match_threshold", 0.80))
    PERSON_THRESHOLD = prof.get("person_threshold", _SID.get("person_threshold", 0.78))
    PERSON_MARGIN = prof.get("person_margin", 0.0)
    CLUSTER_THRESHOLD = prof.get("cluster_threshold", 0.6)
    _diar = _ext = None


def model_for(chunk: dict | None) -> str:
    return MEETING_TAG if (chunk or {}).get("source") == "meeting" else PHONE_TAG


_diar = None
_ext = None
use(PHONE_TAG)


def voiceprint_path(tag: str | None = None) -> Path:
    """Your prints for a model (vectors from different models are not comparable)."""
    tag = tag or MODEL_TAG
    return config.cp("db", "owner_voiceprint.npy" if tag == LEGACY_TAG else f"owner_voiceprint.{tag}.npy")


def doc_model(doc: dict | None) -> str:
    return ((doc or {}).get("speakers") or {}).get("emb_model") or LEGACY_TAG


def doc_embeddings(doc: dict | None, tag: str | None = None) -> dict:
    """Per-speaker embeddings stored in a transcript — only if made with `tag` (default: the doc's own model)."""
    sp = (doc or {}).get("speakers") or {}
    if tag and doc_model(doc) != tag:
        return {}
    return sp.get("embeddings") or {}


def _load(path: Path) -> np.ndarray:
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "a.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path), "-ac", "1", "-ar", "16000", str(wav)],
                       check=True, timeout=1800)
        audio, sr = sf.read(str(wav), dtype="float32")
    return audio


def _extractor():
    global _ext
    if _ext is None:
        _ext = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(EMB), num_threads=4))
    return _ext


def _diarizer(num_clusters: int = -1):
    global _diar
    if _diar is None:
        cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(SEG)), num_threads=4),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(EMB), num_threads=4),
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_clusters, threshold=CLUSTER_THRESHOLD),
            min_duration_on=0.3, min_duration_off=0.5)
        _diar = sherpa_onnx.OfflineSpeakerDiarization(cfg)
    return _diar


def embed(audio: np.ndarray) -> np.ndarray:
    ext = _extractor()
    st = ext.create_stream()
    st.accept_waveform(16000, audio)
    st.input_finished()
    v = np.array(ext.compute(st), dtype=np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


_NEG: dict[str, dict[str, np.ndarray]] = {}
_SOURCES: dict[str, dict[str, int]] = {}      # model -> person -> number of separate recordings their samples come from
MIN_SOURCES = 2   # a voice is NAMED automatically only when that person has samples from >= 2 recordings (2026-09-29:
                  # one sample from a named "unknown voice" cluster made one named person absorb unrelated voices)


def person_negatives(tag: str | None = None) -> dict[str, np.ndarray]:
    """Voices the user said are NOT a person ("Is this Maya?" -> No). A voice closer to one of these than to the
    person's own samples is never given that person's name."""
    tag = tag or MODEL_TAG
    try:
        from . import db
        with db.conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS person_negatives (id INTEGER PRIMARY KEY AUTOINCREMENT, person_id INTEGER NOT NULL, "
                      "vec BLOB NOT NULL, model TEXT, source_chunk TEXT, created REAL)")
            rows = c.execute("SELECT p.name, n.vec FROM person_negatives n JOIN people p ON p.id = n.person_id WHERE n.model = ?",
                             (tag,)).fetchall()
    except Exception:
        rows = []
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(r["name"], []).append(np.frombuffer(r["vec"], dtype=np.float32))
    _NEG[tag] = {k: np.vstack(v) for k, v in out.items()}
    return _NEG[tag]


def person_prints(tag: str | None = None) -> dict[str, np.ndarray]:
    """Voiceprints of named people (from 'this speaker is …' in the app)."""
    person_negatives(tag)
    try:
        from . import db
        with db.conn() as c:
            cols = {r[1] for r in c.execute("PRAGMA table_info(person_prints)")}
            if "model" not in cols:
                c.execute("ALTER TABLE person_prints ADD COLUMN model TEXT")
            rows = c.execute("SELECT p.name, pp.vec FROM person_prints pp JOIN people p ON p.id = pp.person_id "
                             "WHERE COALESCE(pp.model, ?) = ?", (LEGACY_TAG, tag or MODEL_TAG)).fetchall()
    except Exception:
        return {}
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(r["name"], []).append(np.frombuffer(r["vec"], dtype=np.float32))
    try:
        # recordings whose samples AGREE with another recording's samples (two voices that sound nothing alike under
        # one name are a conflict for Teach to resolve, not two confirmations)
        from . import db
        with db.conn() as c:
            src_rows = c.execute("SELECT p.name, COALESCE(pp.source_chunk, pp.id) AS src, pp.vec FROM person_prints pp "
                                 "JOIN people p ON p.id = pp.person_id WHERE COALESCE(pp.model, ?) = ?",
                                 (LEGACY_TAG, tag or MODEL_TAG)).fetchall()
        by: dict[str, dict] = {}
        for r in src_rows:
            by.setdefault(r["name"], {}).setdefault(str(r["src"]), []).append(np.frombuffer(r["vec"], dtype=np.float32))
        agree: dict[str, int] = {}
        for name, srcs in by.items():
            keys = list(srcs)
            ok = set()
            for i, a in enumerate(keys):
                for b in keys[i + 1:]:
                    if any(len(x) == len(y) and float(x @ y) >= 0.35 for x in srcs[a] for y in srcs[b]):
                        ok |= {a, b}
            agree[name] = len(ok) if ok else min(1, len(keys))
        _SOURCES[tag or MODEL_TAG] = agree
    except Exception:
        pass
    return {k: np.vstack(v) for k, v in out.items()}


def load_prints(tag: str | None = None) -> np.ndarray | None:
    """(N, D) matrix: one row per enrolled condition (clean recording, phone far-field, …)."""
    if not voiceprint_path(tag).exists():
        return None
    vp = np.load(voiceprint_path(tag))
    return vp[None, :] if vp.ndim == 1 else vp


def _window_embeddings(a: np.ndarray, win_s: int = 10) -> list[np.ndarray]:
    return [embed(a[i:i + 16000 * win_s]) for i in range(0, len(a), 16000 * win_s) if len(a[i:i + 16000 * win_s]) >= 16000 * 3]


def enroll(files: list[Path], add: bool = False) -> dict:
    """New print from clean speech. add=True appends a print (e.g. a phone/far-field condition) instead of replacing."""
    vecs, secs = [], 0.0
    for f in files:
        a = _load(f)
        secs += len(a) / 16000
        vecs += _window_embeddings(a)
    if not vecs:
        raise ValueError("no usable audio (need >= 3 s)")
    vp = np.mean(vecs, axis=0)
    vp /= np.linalg.norm(vp)
    old = load_prints() if add else None
    mat = np.vstack([old, vp[None, :]]) if old is not None else vp[None, :]
    np.save(voiceprint_path(), mat)
    return {"seconds": round(secs, 1), "windows": len(vecs), "prints": int(mat.shape[0]), "path": str(voiceprint_path())}


def score(e: np.ndarray, prints: np.ndarray) -> float:
    return float(np.max(prints @ e))


def identify_voice(e: np.ndarray, vp: np.ndarray | None, known: dict) -> dict:
    """Open-set: compare one voice with the user AND every known person.
    -> {"owner": score, "person": best name, "pscore": its score, "margin": lead over 2nd, "who": decision or None}"""
    sy = score(e, vp) if vp is not None else -1.0
    ranked = sorted(((float(np.max(m @ e)), n) for n, m in known.items()), reverse=True)
    ps, pn = ranked[0] if ranked else (-1.0, None)
    margin = ps - ranked[1][0] if len(ranked) > 1 else 1.0
    who = None
    if sy >= MATCH_THRESHOLD and sy >= ps:
        who = "Me"
    elif pn and ps >= PERSON_THRESHOLD and margin >= PERSON_MARGIN and ps > sy:
        who = pn
    neg = (_NEG.get(MODEL_TAG) or {}).get(pn)
    if who == pn and neg is not None and neg.shape[1] == len(e) and float(np.max(neg @ e)) >= ps - 0.01:
        who = None                                   # this voice is closer to a "that was NOT them" sample
    maybe = None
    if who == pn and (_SOURCES.get(MODEL_TAG) or {}).get(pn, 0) < MIN_SOURCES:
        who, maybe = None, pn                        # one sample is not enough to name anyone: stays unknown, Teach asks
    return {"owner": round(sy, 3), "person": pn, "pscore": round(ps, 3), "margin": round(margin, 3), "who": who, "maybe": maybe}


def analyze(audio_path: Path, identify: bool = True) -> dict:
    """Speaker turns (+ which cluster is the user). Heavy ONNX work — call via analyze_isolated() from the worker."""
    audio = _load(audio_path)
    if len(audio) < 16000 * 2:
        return {"turns": [], "names": {}, "scores": {}}
    result = _diarizer().process(audio).sort_by_start_time()
    turns = [(float(r.start), float(r.end), int(r.speaker)) for r in result]
    names, scores, embs, suggest = {}, {}, {}, {}
    clusters = sorted({t[2] for t in turns})
    for spk in clusters:                     # one voice embedding per speaker cluster (kept for naming people later)
        pieces = [audio[int(s * 16000):int(e * 16000)] for s, e, k in turns if k == spk]
        clip = np.concatenate(pieces)[:16000 * 60] if pieces else np.zeros(0, np.float32)
        if len(clip) >= 16000 * 2:
            embs[spk] = embed(clip)
    if identify and turns:
        vp = load_prints()
        known = person_prints()
        ids = {k: identify_voice(e, vp, known) for k, e in embs.items()}
        scores = {k: v["owner"] for k, v in ids.items()}
        owner_c = [k for k, v in ids.items() if v["who"] == "Me"]
        owner = max(owner_c, key=lambda k: scores[k]) if owner_c else None      # at most one cluster is the user
        for spk in clusters:
            v = ids.get(spk)
            if spk != owner and v and v["who"] and v["who"] != "Me" and v["who"] not in names.values():
                names[spk] = v["who"]
            elif spk != owner and v and v.get("maybe"):
                suggest[spk] = {"name": v["maybe"], "score": v["pscore"]}
        letters = iter("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        for spk in clusters:
            if spk == owner:
                names[spk] = "Me"
            elif spk not in names:
                names[spk] = f"Speaker {next(letters)}"
    return {"turns": turns, "names": {str(k): v for k, v in names.items()}, "scores": {str(k): v for k, v in scores.items()},
            "embeddings": {str(k): [round(float(x), 5) for x in v] for k, v in embs.items()},
            "suggest": {names[k]: v for k, v in suggest.items() if k in names},
            "enrolled": load_prints() is not None, "emb_model": MODEL_TAG}


def analyze_isolated(audio_path: Path, identify: bool = True, timeout: float | None = None, model: str | None = None) -> dict | None:
    """Runs analyze() in a child process with a hard timeout. The ONNX runtime once spun forever inside the
    long-lived worker (2026-09-23), blocking every queued chunk; a child can simply be killed."""
    import json, sys
    dur = 300.0
    try:
        from .transcribe import probe_duration
        dur = probe_duration(audio_path)
    except Exception:
        pass
    timeout = timeout or 120 + dur * 1.5          # was 60 + 0.5x: under load it timed out and chunks lost their speakers
    # one speaker analysis at a time, machine-wide: two ONNX runs in parallel slowed each other ~10x (2026-09-25)
    import fcntl
    lockf = open(config.cp("db", ".diarize.lock"), "w")
    fcntl.flock(lockf, fcntl.LOCK_EX)
    try:
        r = subprocess.run([sys.executable, "-m", "ear.diarize", str(audio_path), "--model", model or PHONE_TAG] + ([] if identify else ["--no-id"]),
                           capture_output=True, text=True, timeout=timeout, cwd=str(Path(__file__).resolve().parents[1]))
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[-300:])
        return json.loads(r.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        from . import alerts
        alerts.log("WARN", "diarization timed out; continuing without speaker labels", file=str(audio_path), timeout=timeout)
        return None
    finally:
        fcntl.flock(lockf, fcntl.LOCK_UN)
        lockf.close()


def _count_failure():
    """No silent failures: 3 speaker-analysis failures within an hour -> Telegram alert."""
    import time, json
    from . import alerts
    p = config.cp("db", "diarize_failures.json")
    try:
        ts = [t for t in json.loads(p.read_text()) if time.time() - t < 3600]
    except Exception:
        ts = []
    ts.append(time.time())
    p.write_text(json.dumps(ts))
    if len(ts) >= 3:
        alerts.alert("diarize_failing", "Speaker recognition is failing",
                     f"{len(ts)} recordings in the last hour could not be analysed for speakers (timeout). They will be "
                     "retried automatically; if this continues the home server Mac is overloaded.")


def label(audio_path: Path, doc: dict):
    """Mutates doc['segments'][*]['speaker'] and adds doc['speakers']."""
    apply(analyze_isolated(audio_path), doc)


def apply(res: dict | None, doc: dict):
    """Puts the result of analyze_isolated() onto the transcript's segments. Split from label() so the worker can
    run the analysis (CPU, audio only) at the same time as Whisper (GPU) on the same chunk."""
    if res is None:                               # timed out / crashed: mark it so it is retried, and say so
        doc["speakers"] = {"pending": "diarization_failed", "since": __import__("time").time()}
        _count_failure()
        return
    if not res["turns"]:
        return
    names = {int(k): v for k, v in res["names"].items()}
    for s in doc["segments"]:
        best, ov = None, 0.0
        for a, b, k in res["turns"]:
            o = min(b, s["end"]) - max(a, s["start"])
            if o > ov:
                best, ov = k, o
        s["speaker"] = names.get(best) if best is not None else None
    doc["speakers"] = {"labels": sorted(set(names.values())),
                       "owner_scores": {names[int(k)]: round(v, 3) for k, v in res["scores"].items()},
                       "embeddings": {names[int(k)]: v for k, v in res.get("embeddings", {}).items() if int(k) in names},
                       "enrolled": res.get("enrolled"), "emb_model": res.get("emb_model", LEGACY_TAG),
                       "suggestions": res.get("suggest") or {}}


def score_spans(audio_path: Path, spans: list) -> list:
    """Open-set identification of each (start, end) span of a mono 16 kHz file (see identify_voice()); None when too short."""
    audio, sr = sf.read(str(audio_path), dtype="float32")
    vp, known = load_prints(), person_prints()
    out = []
    for a, b in spans:
        clip = audio[int(max(0, a) * sr):int(b * sr)]
        out.append(None if len(clip) < sr * 1.5 else identify_voice(embed(clip), vp, known))
    return out


def score_spans_isolated(audio_path: Path, spans: list, timeout: float | None = None, model: str | None = None) -> list | None:
    """score_spans() in a child process with a hard timeout (see analyze_isolated)."""
    import json, sys, tempfile, os
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(spans, f)
        sp = f.name
    try:
        r = subprocess.run([sys.executable, "-m", "ear.diarize", str(audio_path), "--model", model or PHONE_TAG, "--spans", sp], capture_output=True, text=True,
                           timeout=timeout or 60 + 2 * len(spans), cwd=str(Path(__file__).resolve().parents[1]))
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[-300:])
        return json.loads(r.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        from . import alerts
        alerts.log("WARN", "voice span scoring timed out", file=str(audio_path))
        return None
    finally:
        os.unlink(sp)


def embed_spans(audio_path: Path, spans: list) -> list:
    """Voice embedding per (start, end) span of a mono 16 kHz wav; None when shorter than 2 s."""
    audio, sr = sf.read(str(audio_path), dtype="float32")
    out = []
    for a, b in spans:
        clip = audio[int(max(0, a) * sr):int(b * sr)]
        out.append(None if len(clip) < sr * 2 else [round(float(x), 5) for x in embed(clip)])
    return out


def embed_spans_isolated(audio_path: Path, spans: list, model: str | None = None) -> list | None:
    import json, sys, tempfile, os
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(spans, f)
        sp = f.name
    try:
        r = subprocess.run([sys.executable, "-m", "ear.diarize", str(audio_path), "--model", model or PHONE_TAG, "--embed-spans", sp], capture_output=True,
                           text=True, timeout=60 + 3 * len(spans), cwd=str(Path(__file__).resolve().parents[1]))
        return json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else None
    except subprocess.TimeoutExpired:
        return None
    finally:
        os.unlink(sp)


if __name__ == "__main__":
    import json, sys
    if "--model" in sys.argv:
        use(sys.argv[sys.argv.index("--model") + 1])
    if "--embed-spans" in sys.argv:
        print(json.dumps(embed_spans(Path(sys.argv[1]), json.load(open(sys.argv[sys.argv.index("--embed-spans") + 1])))))
    elif "--spans" in sys.argv:
        print(json.dumps(score_spans(Path(sys.argv[1]), json.load(open(sys.argv[sys.argv.index("--spans") + 1])))))
    else:
        print(json.dumps(analyze(Path(sys.argv[1]), identify="--no-id" not in sys.argv)))
