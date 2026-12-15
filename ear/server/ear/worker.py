"""Transcription + extraction worker.

Consumes aios.capture.android.> (durable 'ear-worker') as a wake-up signal; the SQLite ledger is the
queue of record, so nothing is lost if NATS is briefly down. Priority: calls first, ambient batched
and deferred while a 70B model occupies the GPU (F16).

Audio lifecycle (rule 1 + F5 + F7):
  gate PASS  -> transcript written -> audio to quarantine, delete_after = now+72h (pilot) or deleted now
  gate FAIL  -> re-run once with large-v3 (inside transcribe_with_gate) -> still FAIL -> quarantine
                indefinitely + Telegram alert. Never deleted automatically.
"""
from __future__ import annotations
import asyncio, json, os, shutil, sys, time, traceback
from datetime import datetime
from pathlib import Path
from . import alerts, bus, config, db, extract, index, llm, notes, transcribe

C = config.cfg()
BEAT = Path(os.path.expanduser("~/ai/autostart/logs/aios-ear-worker.beat"))


def beat():
    BEAT.parent.mkdir(parents=True, exist_ok=True)
    BEAT.touch()


def in_pilot() -> bool:
    return datetime.now(notes.TZ).strftime("%Y-%m-%d") <= C["retention"]["pilot_until"]


def gpu_busy() -> bool:
    marks = C["scheduling"]["heavy_model_markers"]
    return any(any(mk in m for mk in marks) for m in llm.loaded_models())


def next_job(stage: str) -> dict | None:
    want = "received" if stage == "transcribe" else "transcribed"
    with db.conn() as c:
        rows = c.execute("SELECT * FROM chunks WHERE status=? AND COALESCE(next_try, 0) <= ? "
                         "ORDER BY priority - (? - received_at) / 1800.0, received_at LIMIT 20",      # ageing (see main_loop)
                         (want, time.time(), time.time())).fetchall()
    if not rows:
        return None
    busy = gpu_busy()
    defer = C["scheduling"]["ambient_max_defer_minutes"] * 60
    for r in rows:
        r = dict(r)
        if r["source"] == "ambient" and busy and time.time() - r["received_at"] < defer:
            continue   # batch ambient later; calls go now
        return r
    return None


def _quarantine(chunk: dict, delete_after: float | None) -> str:
    src = Path(chunk["audio_path"])
    dst = config.cp("quarantine", src.name)
    if src.exists() and src != dst:
        shutil.move(str(src), dst)
    db.update_chunk(chunk["id"], audio_path=str(dst), audio_state="quarantine", delete_after=delete_after)
    return str(dst)


def _delete_audio(chunk_id: str, path: str, why: str):
    Path(path).unlink(missing_ok=True)
    db.update_chunk(chunk_id, audio_state="deleted", delete_after=None)
    db.event("delete", "audio_deleted", f"{why}: {Path(path).name}", chunk_id)
    alerts.log("DELETE", "audio deleted", chunk=chunk_id, why=why)


def _duplicate_of(chunk: dict) -> str | None:
    """Two Mac app instances record the same meeting (starts ~1 s apart, different meeting ids). Keep one copy:
    the newer app's (it carries speaker names), else the first to arrive."""
    if chunk["source"] != "meeting" or not chunk.get("start_epoch"):
        return None
    mine = json.loads(chunk.get("meta_json") or "{}")
    with db.conn() as c:
        twins = [dict(r) for r in c.execute(
            "SELECT id, meta_json, received_at, status FROM chunks WHERE source='meeting' AND device_id=? AND id!=? "
            "AND ABS(COALESCE(start_epoch,0) - ?) < 5 AND status != 'duplicate'", (chunk["device_id"], cid_of(chunk), chunk["start_epoch"]))]
    for t in twins:
        tm = json.loads(t.get("meta_json") or "{}")
        if tm.get("meeting_id") == mine.get("meeting_id"):
            continue
        t_new, m_new = "speaker_source" in tm, "speaker_source" in mine
        if t_new and not m_new or (t_new == m_new and t["received_at"] < chunk["received_at"]):
            return t["id"]
    return None


def cid_of(chunk: dict) -> str:
    return chunk["id"]


def _covered_by_meeting(chunk: dict) -> str | None:
    """A phone (ambient) chunk recorded while the laptop was recording a meeting is the same conversation, heard
    worse: the Mac recording has the user's mic AND the call. Skip the phone copy if >= 80% of it is covered."""
    if chunk["source"] != "ambient" or not chunk.get("start_epoch") or not chunk.get("end_epoch"):
        return None
    a, b = chunk["start_epoch"], chunk["end_epoch"]
    if b - a < 30:
        return None
    with db.conn() as c:
        ms = c.execute("SELECT id, status, transcript_path, start_epoch, end_epoch FROM chunks WHERE source='meeting' "
                       "AND status NOT IN ('duplicate') AND start_epoch < ? AND end_epoch > ? ORDER BY start_epoch", (b, a)).fetchall()
    cov, ids, cur, pending = 0.0, [], a, False
    for m in ms:
        s0, e0 = max(m["start_epoch"], cur), min(m["end_epoch"], b)
        if e0 <= s0:
            continue
        if m["status"] in ("received", "transcribing", "transcribed", "extracting"):
            pending = True
        elif m["status"] == "done":
            try:                                   # only a real meeting the user is in counts (not a video left playing)
                d = json.loads(Path(m["transcript_path"]).read_text(encoding="utf-8"))
                if not any(x.get("speaker") == "Me" for x in d.get("segments", [])):
                    continue
            except Exception:
                continue
        else:
            continue
        cov += e0 - s0; cur = e0; ids.append(m["id"])
    if not ids or cov < 0.8 * (b - a):
        return None
    return "wait" if pending else ids[0]


async def do_transcribe(chunk: dict):
    cid = chunk["id"]
    covered = _covered_by_meeting(chunk)
    if covered == "wait":                         # the laptop recording of this time is not processed yet
        db.update_chunk(cid, next_try=time.time() + 600)
        return
    if covered:
        _quarantine(chunk, time.time() + C["retention"]["pilot_quarantine_hours"] * 3600)
        db.update_chunk(cid, status="covered", last_error=f"same time as the laptop meeting recording {covered}")
        db.event("info", "covered_by_meeting", covered, cid)
        return
    # silence first: a recorder that saved only silence (e.g. Cube ACR without its connector) must not cost minutes of
    # Whisper fallbacks (2026-09-25: 9 min of large-v3 on a silent 7-min call)
    if chunk["source"] in ("call", "ambient") and chunk.get("audio_path"):
        peak = await asyncio.to_thread(transcribe.max_volume_db, Path(chunk["audio_path"]))
        if peak is not None and peak < -60:
            _quarantine(chunk, time.time() + C["retention"]["pilot_quarantine_hours"] * 3600)
            db.update_chunk(cid, status="no_speech", last_error=f"silent recording (peak {peak:.0f} dB)",
                            gate_json=db.dumps({"ok": False, "reasons": ["silent_recording"], "metrics": {"peak_db": peak}}))
            db.event("info", "silent_recording", f"peak {peak:.0f} dB", cid)
            if chunk["source"] == "call":
                alerts.alert("silent_call_recording", "Call recordings are silent",
                             "A call recording contains only silence. If it came from Cube ACR: enable its App Connector "
                             "(Settings → Accessibility → Installed apps → Cube ACR App Connector), use Samsung's own "
                             "auto-record for normal calls, then make a 20-second test call.")
            return
    twin = _duplicate_of(chunk)
    if twin:
        _quarantine(chunk, time.time() + C["retention"]["pilot_quarantine_hours"] * 3600)
        db.update_chunk(cid, status="duplicate", last_error=f"same meeting recorded twice (two Mac apps?); kept {twin}")
        db.event("warn", "duplicate_recording", f"kept {twin}", cid)
        alerts.alert("mac_duplicate", "Meetings are being recorded twice",
                     "Two AIOS Ear apps are running on the laptop. The duplicate copy is skipped, but quit and delete "
                     "the older AIOS Ear (keep 1.3.0 in Applications).")
        return
    db.update_chunk(cid, status="transcribing", attempts=chunk["attempts"] + 1)
    span = (chunk["end_epoch"] - chunk["start_epoch"]) if chunk.get("start_epoch") and chunk.get("end_epoch") else None
    lang = None
    try:
        lang = json.loads(chunk.get("meta_json") or "{}").get("language")
    except Exception:
        pass
    fn = transcribe.transcribe_meeting if chunk["source"] == "meeting" else transcribe.transcribe_with_gate
    # speaker analysis needs only the audio: start it now on the CPU while Whisper runs on the GPU (2026-10-04: run
    # one after the other they took ~2 + ~3 min per 5-min clip; a second lane instead made two Whispers fight the GPU)
    global _PRE
    pre = None
    if chunk["source"] != "meeting" and os.environ.get("EAR_DIARIZE", "1") == "1" and (_PRE is None or _PRE.done()):
        from . import diarize                    # at most one ahead: silent clips finish Whisper fast and must not pile up
        pre = _PRE = asyncio.ensure_future(asyncio.to_thread(diarize.analyze_isolated, Path(chunk["audio_path"])))
        pre.add_done_callback(lambda t: t.cancelled() or t.exception())      # never an unobserved error
    res = await asyncio.to_thread(fn, Path(chunk["audio_path"]), span, lang)
    tr = res["transcript"]
    doc = {"id": cid, "sha256": chunk["sha256"], "device_id": chunk["device_id"], "source": chunk["source"],
           "start_ts": chunk["start_ts"], "end_ts": chunk["end_ts"], "counterparty": chunk.get("counterparty"),
           "direction": chunk.get("direction"), "sim": chunk.get("sim"), "media_playing": bool(chunk.get("media_playing")),
           "audio_duration_s": res["audio_duration_s"], "gate": res["gate"], "attempts": res["attempts"], **tr}
    try:                                        # sound-alike spelling fix for known names ("sammi" -> Sami)
        from . import vocab
        nfix = vocab.fix(doc)
        if nfix:
            doc["name_fixes"] = nfix
    except Exception as e:
        db.event("warn", "vocab_fix_failed", str(e)[:300], cid)
    if chunk["source"] == "meeting":
        try:                                    # names shown by the meeting app itself beat any voice model
            from . import screen_names
            meta = json.loads(chunk.get("meta_json") or "{}")
            if meta.get("speaker_timeline"):
                r = screen_names.apply(doc, meta)
                db.event("info", "screen_names", json.dumps(r), cid)
                if r.get("named"):                      # the meeting app said who spoke: keep those voices
                    from . import voices
                    r["voices_learned"] = voices.learn_from_screen(chunk, doc)
        except Exception as e:
            db.event("warn", "screen_names_failed", str(e)[:300], cid)
    if tr["segments"] and not tr.get("diarized") and os.environ.get("EAR_DIARIZE", "1") == "1":
        try:
            from . import diarize
            an = await pre if pre is not None else await asyncio.to_thread(diarize.analyze_isolated, Path(chunk["audio_path"]))
            diarize.apply(an, doc)
        except Exception as e:
            db.event("warn", "diarize_failed", str(e)[:300], cid)
    dt = notes.local_dt(chunk)
    tpath = config.cp("transcripts", f"{dt:%Y}", f"{dt:%m}", f"{dt:%d}", f"{cid}.json")
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    common = dict(transcript_path=str(tpath), audio_duration_s=res["audio_duration_s"],
                  speech_duration_s=res["gate"]["metrics"].get("speech_duration_s"),
                  language=tr["language"], model=tr["model"], gate_json=db.dumps(res["gate"]))

    if not tr["segments"] and chunk["source"] == "call":
        # a call recorder that saved SILENCE is a setup problem (e.g. Cube ACR without its App Connector), not a
        # transcription problem: say so once, clearly, instead of a vague quality-gate failure
        peak = await asyncio.to_thread(transcribe.max_volume_db, Path(chunk["audio_path"]))
        if peak is not None and peak < -60:
            res["no_speech"] = True
            res["gate"]["reasons"] = ["silent_recording"]
            common["gate_json"] = db.dumps(res["gate"])
            app = (chunk.get("direction") or "").split(":")[-1]
            alerts.alert("silent_call_recording", "Call recordings are silent",
                         f"A {res['audio_duration_s'] / 60:.0f}-min call recording ({chunk.get('orig_filename') or cid}, {app}) contains "
                         f"only silence (peak {peak:.0f} dB), so nothing can be transcribed. If it came from Cube ACR: install "
                         "and enable Cube's App Connector (Settings → Accessibility → Installed apps → Cube ACR App Connector → On), "
                         "and use Samsung's own auto-record for normal phone calls (Phone → Settings → Record calls → "
                         "Auto record calls → All calls). Then make a 20-second test call.")
    if not res.get("ok") and res["gate"]["reasons"] == ["empty_transcript"] and chunk["source"] == "ambient":
        res["no_speech"] = True        # both models heard no words at all in a phone clip: music/noise, not a failure
    NOISE = ("low_confidence", "looping", "looping_short", "compression_ratio", "stock_phrase")
    if not res.get("ok") and chunk["source"] == "ambient" and res["gate"]["reasons"] and \
            all(r.split(" ")[0].split("=")[0] in NOISE for r in res["gate"]["reasons"]):
        # a phone clip that still loops / has near-zero confidence after the beam-search rerun is TV, music or noise;
        # it is counted as noise (quality report), not raised as a failure. Calls and meetings keep the strict alert.
        res["no_speech"] = True
        common["last_error"] = "noise: " + "; ".join(res["gate"]["reasons"])[:300]
    if res.get("no_speech"):
        # phone VAD fired on a short noise blip; nothing to protect -> normal expiry, no alert
        db.update_chunk(cid, status="no_speech", **({"last_error": None} | common))
        _quarantine(chunk, time.time() + C["retention"]["pilot_quarantine_hours"] * 3600)
        db.event("info", "no_speech", f"{res['audio_duration_s']:.0f}s clip without speech", cid)
        return

    if not res["ok"]:
        db.update_chunk(cid, status="gate_failed", last_error="; ".join(res["gate"]["reasons"]), **common)
        _quarantine({**chunk, "audio_path": chunk["audio_path"]}, None)   # kept until a human decides
        db.event("error", "gate_failed", "; ".join(res["gate"]["reasons"]), cid)
        with db.conn() as c:
            n = c.execute("SELECT COUNT(*) FROM chunks WHERE status='gate_failed' AND updated_at>?",
                          (time.time() - 3600,)).fetchone()[0]
        if n >= C["quality_gate"].get("alert_after_per_hour", 3):
            # single rejections (TV, kids, mumbling) are reported in every hourly digest's status line;
            # a burst means something systemic (mic, language, model) and gets its own alert
            alerts.alert("gate_failed", "Transcript failed quality gate",
                     f"Chunk {cid} ({chunk['source']}, {res['audio_duration_s']:.0f}s) rejected after re-run: "
                     f"{'; '.join(res['gate']['reasons'])}. Audio kept encrypted in quarantine, no transcript published. "
                     f"({n} gate failures in the last hour.) Review: ear-admin failed")
        await _status("gate_failed", {"chunk_id": cid, "reasons": res["gate"]["reasons"]})
        return

    db.update_chunk(cid, status="transcribed", last_error=None, **common)
    alerts.resolve(f"failed:{cid}", f"Chunk {cid} transcribed after all.")     # an earlier failure alert is over
    if in_pilot():
        _quarantine(chunk, time.time() + C["retention"]["pilot_quarantine_hours"] * 3600)
        db.event("info", "quarantined", f"pilot: delete after {C['retention']['pilot_quarantine_hours']}h", cid)
    else:
        _delete_audio(cid, chunk["audio_path"], "verified transcript")
    await _status("transcribed", {"chunk_id": cid, "words": res["gate"]["metrics"]["words"],
                                  "language": tr["language"], "model": tr["model"]})


async def do_extract(chunk: dict):
    cid = chunk["id"]
    if chunk["source"] == "call":
        try:                                        # the one other voice in a call is the contact: name + learn it
            from . import voices
            await asyncio.to_thread(voices.name_call_contact, chunk)
        except Exception as e:
            db.event("warn", "call_voice_failed", str(e)[:300], cid)
    db.update_chunk(cid, status="extracting")
    doc = json.loads(Path(chunk["transcript_path"]).read_text(encoding="utf-8"))
    words = len(doc.get("text", "").split())
    from . import media
    if chunk["source"] == "ambient":
        try:                                        # what was on the screens: dictating to an AI? a video playing?
            from . import context
            cx = context.annotate(doc, chunk)
            if cx["dictation"] or cx["media"]:
                Path(chunk["transcript_path"]).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:
            db.event("warn", "context_failed", str(e)[:300], cid)
    if media.is_media(doc, chunk):
        # the phone was playing reels/videos and the user barely spoke: not a conversation, no people, no to-dos
        media.relabel(doc)
        Path(chunk["transcript_path"]).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        ex = media.extraction(doc, C["llm"]["model"])
    elif words < C.get("fragments", {}).get("min_words_for_summary", 25):
        # A short fragment summarised alone is noise ("insufficient context"). Keep it as a fragment:
        # commitments are still extracted, and the conversation-level summary happens in ear-hourly / ear-daily.
        from . import todos
        com = await asyncio.to_thread(todos.for_chunk, doc, doc, cid) if words >= 4 else \
            {"commitments_by_me": [], "commitments_owed_to_me": [], "decisions_made": []}
        ex = {"model": C["llm"]["model"], "fragment": True, "category": "fragment", "summary": "", "people": [],
              "participants": [], "topics": [], "action_items": [], "decisions": [], "broadcast_like": False, **com}
    else:
        ex = await asyncio.to_thread(extract.extract, doc, doc)
    if not ex.get("media") and media.confirmed_by_content(ex, chunk):
        # phone was playing media and the content is broadcast (e.g. an audiobook narrator that sounds like the user)
        media.relabel(doc, include_owner=True)
        Path(chunk["transcript_path"]).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        ex = media.extraction(doc, C["llm"]["model"])
    dt = notes.local_dt(chunk)
    epath = config.cp("extractions", f"{dt:%Y-%m-%d}", f"{cid}.json")
    epath.parent.mkdir(parents=True, exist_ok=True)
    epath.write_text(json.dumps({"id": cid, **ex}, ensure_ascii=False, indent=1), encoding="utf-8")
    day = f"{dt:%Y-%m-%d}"
    db.update_chunk(cid, extraction_path=str(epath), category=ex.get("category"),
                    people_json=db.dumps(ex.get("people", [])))
    chunk = db.get_chunk(cid)
    index.add(chunk, ex, day)
    try:
        from . import convo
        convo.index_transcript(chunk, day)
        convo.refresh(30)
    except Exception as e:
        db.event("warn", "convo_refresh_failed", str(e)[:300], cid)
    note = None
    if chunk["source"] == "call":
        note = notes.write_call_note(chunk, ex)
        db.update_chunk(cid, note_path=note)
    db.update_chunk(cid, status="done")
    if chunk["source"] == "meeting":
        try:
            if json.loads(chunk.get("meta_json") or "{}").get("final"):
                from . import hourly
                await asyncio.to_thread(hourly.finalize_meetings)
        except Exception as e:
            db.event("warn", "meeting_note_failed", str(e)[:300], cid)
    day_note = notes.write_day_note(day)
    if chunk["source"] != "call":
        db.update_chunk(cid, note_path=day_note)
    db.event("info", "extracted", f"category={ex.get('category')} note={note or day_note}", cid)
    await _status("extracted", {"chunk_id": cid, "category": ex.get("category"), "note": note or day_note})


async def _status(kind, payload):
    try:
        await bus.publish_status(kind, payload)
    except Exception as e:
        alerts.log("WARN", "status publish failed", err=str(e))


def janitor():
    now = time.time()
    with db.conn() as c:
        rows = c.execute("SELECT id, audio_path FROM chunks WHERE audio_state='quarantine' AND delete_after IS NOT NULL "
                         "AND delete_after < ?", (now,)).fetchall()
    for r in rows:
        _delete_audio(r["id"], r["audio_path"], "pilot quarantine expired")
    # stuck jobs (worker crashed mid-flight) go back to the queue
    with db.conn() as c:
        c.execute("UPDATE chunks SET status='received' WHERE status='transcribing' AND updated_at < ?", (now - 3 * 3600,))
        c.execute("UPDATE chunks SET status='transcribed' WHERE status='extracting' AND updated_at < ?", (now - 3600,))


async def handle_failure(chunk: dict, stage: str, e: Exception):
    cid = chunk["id"]
    tb = traceback.format_exc(limit=3)
    attempts = (db.get_chunk(cid) or {}).get("attempts", 1)
    db.event("error", f"{stage}_error", f"{e}\n{tb}", cid)
    retry_status = "received" if stage == "transcribe" else "transcribed"
    if stage == "extract":
        with db.conn() as c:
            c.execute("UPDATE chunks SET attempts=attempts+1 WHERE id=?", (cid,))
        attempts += 1
    if attempts >= 4:
        db.update_chunk(cid, status="failed", last_error=f"{stage}: {e}"[:500])
        alerts.alert(f"failed:{cid}", f"{stage.title()} failed 3x",
                     f"Chunk {cid} ({chunk['source']}): {str(e)[:300]}. Audio retained. Retry: ear-admin retry {cid}",
                     severity="critical")
    else:
        # back off (1, 5, 15 min): a system-wide fault (e.g. a broken ffmpeg after an upgrade) must not burn
        # every retry within seconds
        delay = [60, 300, 900][min(attempts, 3) - 1] if attempts else 60
        db.update_chunk(cid, status=retry_status, last_error=f"{stage}: {e}"[:500], next_try=time.time() + delay)


_PRE = None          # the speaker analysis running alongside Whisper (see do_transcribe)


async def main_loop():
    if not config.vault_ok():
        alerts.alert("vault_unmounted", "Vault / Capture-Private not mounted", "Worker waiting for the volume.",
                     severity="critical")
    sub = None
    last_jan = 0.0
    if config.vault_ok():
        # single worker: anything "in progress" at startup was orphaned by a previous run — requeue it now
        with db.conn() as c:
            n1 = c.execute("UPDATE chunks SET status='received' WHERE status='transcribing'").rowcount
            n2 = c.execute("UPDATE chunks SET status='transcribed' WHERE status='extracting'").rowcount
        if n1 or n2:
            alerts.log("INFO", "requeued orphaned jobs at startup", transcribing=n1, extracting=n2)
    # Two lanes in parallel: transcription (Whisper on the GPU + diarization on the CPU) and extraction (the local
    # LLM). They pick disjoint statuses ('received' vs 'transcribed'), so they never take the same chunk. Before
    # 2026-09-25 one loop did one job at a time and a busy meeting day queued up for hours.
    n_tr = int(C.get("scheduling", {}).get("transcribe_lanes", 2))
    # several transcription lanes: next_job() + the status update at the top of do_transcribe() run without an
    # await in between, so two lanes can never claim the same chunk
    await asyncio.gather(*[_lane("transcribe") for _ in range(n_tr)], _lane("extract"), _housekeeping())


async def _lane(stage: str):
    inited = False
    while True:
        beat()
        if not config.vault_ok():
            await asyncio.sleep(30)
            inited = False
            continue
        if not inited:                            # schema/migrations once per lane, not every loop (write locks)
            db.init(); inited = True
        job = next_job(stage)
        if not job:
            await asyncio.sleep(5)
            continue
        try:
            await (do_transcribe(job) if stage == "transcribe" else do_extract(job))
        except Exception as e:
            await handle_failure(job, stage, e)


def _retry_speakers(limit: int = 2) -> int:
    """Chunks saved without speakers (analysis timed out) get analysed again while their audio is still kept.
    Also picks up chunks from before this retry existed (no speaker on any line). Conversations are re-summarised."""
    from . import diarize, convo
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM chunks WHERE status='done' AND source IN ('ambient','call') AND audio_state='quarantine' "
            "AND transcript_path IS NOT NULL AND received_at > strftime('%s','now') - 3*86400 ORDER BY received_at DESC LIMIT 400")]
    done = 0
    for ch in rows:
        if done >= limit:
            break
        try:
            doc = json.loads(Path(ch["transcript_path"]).read_text(encoding="utf-8"))
        except Exception:
            continue
        sp = doc.get("speakers") or {}
        missing = sp.get("pending") or (doc.get("segments") and not any(s.get("speaker") for s in doc["segments"]))
        if not missing or sp.get("media") or sp.get("retried", 0) >= 3:
            continue
        diarize.label(Path(ch["audio_path"]), doc)
        doc.setdefault("speakers", {})["retried"] = sp.get("retried", 0) + 1
        Path(ch["transcript_path"]).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        convo.index_transcript(ch, f"{notes.local_dt(ch):%Y-%m-%d}")
        with db.conn() as c:
            c.execute("UPDATE conversations SET summarized_n=0 WHERE chunk_ids LIKE ?", (f'%"{ch["id"]}"%',))
        db.event("info", "speakers_retried", json.dumps((doc.get("speakers") or {}).get("labels")), ch["id"])
        done += 1
    return done


def _lane_busy() -> bool:
    with db.conn() as c:
        return bool(c.execute("SELECT 1 FROM chunks WHERE status='transcribing' LIMIT 1").fetchone())


def _queue_empty() -> bool:
    with db.conn() as c:
        return not c.execute("SELECT 1 FROM chunks WHERE status IN ('received','transcribing','transcribed','extracting') "
                             "LIMIT 1").fetchone()


_bg = {"media": 0.0, "reembed": 0.0, "loops": 0.0, "teach": 0.0}


def _background_llm() -> str | None:
    """Idle-time local-model work, ONE unit per call, most valuable first:
    chapters (long conversations) -> threads (map each conversation onto the ongoing matters) -> meeting recaps ->
    closing the loop on to-dos (every 2 h) -> Teach questions + relation guesses (every 3 h) -> today's media diary
    (hourly) -> embeddings left from an older model."""
    from datetime import datetime
    from . import brain, chapters, lifemodel, loops, media_diary, recap, teach, threads
    for cid in chapters.pending(1):
        t = time.time()
        chs = chapters.build(cid)
        alerts.log("INFO", "chapters built", conv=cid, n=len(chs or []), secs=round(time.time() - t))
        return "chapters"
    for cid in threads.pending(1):
        t = time.time()
        ids = threads.assign(cid)
        alerts.log("INFO", "threads assigned", conv=cid, threads=ids, secs=round(time.time() - t))
        return "threads"
    for cid in recap.pending(1):
        recap.build(cid)
        recap.send_fresh()
        return "recap"
    if time.time() - _bg["loops"] > 2 * 3600:
        _bg["loops"] = time.time()
        loops.run()
        return "loops"
    if time.time() - _bg["teach"] > 3 * 3600:
        _bg["teach"] = time.time()
        lifemodel.infer_relations()
        threads.merge_pass()
        teach.generate()
        return "teach"
    if time.time() - _bg["media"] > 3600:
        _bg["media"] = time.time()
        media_diary.label(f"{datetime.now(notes.TZ):%Y-%m-%d}")
        return "media"
    if time.time() - _bg["reembed"] > 1800:
        _bg["reembed"] = time.time()
        if brain.reembed(256) or brain.prune_vectors():
            return "reembed"
    return None


async def _housekeeping():
    sub, last_jan, last_retry, last_bg = None, 0.0, 0.0, 0.0
    while True:
        if not config.vault_ok():
            await asyncio.sleep(30)
            continue
        if sub is None:
            try:
                j = await bus.js()
                sub = await j.pull_subscribe("aios.capture.android.>", durable="ear-worker", stream=bus.STREAM)
            except Exception as e:
                alerts.log("WARN", "NATS subscribe failed; polling ledger only", err=str(e))
        # speaker retries are background work: at most one every 150 s, and never while the main lane is transcribing
        # (both need the single diarization slot; greedy retries starved the queue, 2026-09-26)
        if time.time() - last_retry > 150 and not _lane_busy():
            last_retry = time.time()
            try:
                await asyncio.to_thread(_retry_speakers, 1)
            except Exception as e:
                alerts.log("WARN", "speaker retry failed", err=str(e))
        # chapters etc.: only when every recording is processed (new audio always goes first)
        if time.time() - last_bg > 60 and _queue_empty():
            try:
                did = await asyncio.to_thread(_background_llm)
            except Exception as e:
                did = None
                alerts.log("WARN", "background LLM work failed", err=str(e))
            last_bg = time.time() - (55 if did else 0)       # more to do: next unit in ~5 s; idle: check again in a minute
        if time.time() - last_jan > 300:
            try:
                await asyncio.to_thread(janitor)
            except Exception as e:
                alerts.log("ERROR", "janitor failed", err=str(e))
            last_jan = time.time()
        if sub is not None:                       # ack wake-up messages so the durable consumer does not pile up
            try:
                for m in await sub.fetch(10, timeout=10):
                    await m.ack()
            except Exception:
                pass
        else:
            await asyncio.sleep(10)


def main():
    os.nice(10)   # yield CPU to interactive work; GPU arbitration is handled by next_job()
    asyncio.run(main_loop())


if __name__ == "__main__":
    main()
