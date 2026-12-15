# AIOS Ear

> [!IMPORTANT]
> **Consent first.** Recording conversations is regulated: many places require every party's consent, and workplaces often
> have their own rules. AIOS Ear is built for capturing *your own* day with the knowledge of the people around you. You are
> responsible for using it lawfully. Calls and meetings should only be captured where everyone has agreed.

Private, always-on capture on the Android phone, turned into transcripts, summaries and commitments on the home server Mac.
It uses Tailscale only; no third-party cloud or public endpoint is involved. Audio is short-lived, and only transcripts persist.

```
Android phone (AIOS Ear APK)                         home server Mac
 mic ─► Silero VAD ─► AAC ─► AES-GCM chunk ─┐
 Samsung call recorder ─► ingester ─────────┼─► HTTPS (tailscale serve /ear) ─► ear-server :8830 ─► Capture-Private/inbox
 heartbeat / gaps every 5 min ──────────────┘                                        │  NATS aios.capture.android.{ambient|call}
                                                                                     ▼
                                     ear-worker: ffmpeg → whisper.cpp large-v3-turbo + Silero VAD → quality gate (F5)
                                                 → rerun large-v3 if needed → speaker ID (sherpa-onnx, owner voice enrolled)
                                                 → qwen3.6 extraction (summary · category · commitments)
                                                 → Capture-Private/transcripts   (raw, encrypted, never agent-readable)
                                                 → Vault/00-Inbox/{Capture,Calls}  (distilled only, linked by id)
                                     ear-daily (23:50, 07:45): to-dos · debrief · time report · Sunday weekly · Telegram
```

## Where things are

| What | Where |
|---|---|
| Server code | `server/ear/` (FastAPI + worker), config `server/config/ear.yaml` |
| Android app | `android/` · APK at `android/app/build/outputs/apk/release/app-release.apk` |
| Intelligence test CLI | `intel/aios-ear-test.py` + `intel/sample-company-checkin.txt` |
| Encrypted store | `/Volumes/Vault/Capture-Private` → symlink to `/Volumes/Capture-Private` (AES-256 sparsebundle `/Volumes/Vault/Capture-Private.sparsebundle`, key in login Keychain as `aios-ear-capture-private`) |
| Ledger DB | `Capture-Private/db/ear.db` (chunks, heartbeats, gaps, commitments, FTS index) |
| Distilled notes | `Vault/00-Inbox/Capture/YYYY-MM-DD*.md`, `Vault/00-Inbox/Calls/<Contact>/…` |
| APK signing key | `android/keystore/` (git-ignored). A backup is in `Capture-Private/keys/`, and the password is in Keychain as `aios-ear-apk-keystore` |
| Logs | `~/ai/autostart/logs/aios-ear.log` (alerts), `dev.aios.aios-ear-*.log` |
| LaunchAgents | `dev.aios.aios-ear-{mount,server,worker,mcp,hourly,daily,nudge,guardian}` |
| Network | `https://aios-host.your-tailnet.ts.net/ear` (tailnet-only `tailscale serve`), fallback `http://100.64.0.10:8830/ear` |

## Operating it

```bash
E="$AIOS_HOME/server/bin"
$E/ear-admin status                 # the numbers Mission Control shows
$E/ear-admin pair phone              # new phone token + QR (revokes the old one)
$E/ear-admin token revoke phone      # lost phone
$E/ear-admin failed                 # chunks held back by the quality gate
$E/ear-admin retry <id> --lang en   # re-transcribe (e.g. force English for Hinglish)
$E/ear-admin release <id>           # you decided: delete that quarantined audio now
$E/ear-admin enroll clean-voice.m4a # enroll YOUR voice (3–5 min of clean speech)
$E/ear-admin query "timetable"      # capture index (loopback only)
$E/ear-admin compare-lang x.m4a     # hi / auto / en side by side (F12)
$E/ear-daily day 2026-09-23         # rebuild a day's rollups
$E/ear-hourly --force --dry-run     # preview the next hourly Telegram digest
$E/ear-soak report --days 7         # reliability / silent-failure report
$E/ear-admin pair-mac               # (re)send the laptop app + token
$E/ear-admin enroll --chunks <id>   # add a voiceprint from a chunk that is definitely you
"$AIOS_HOME/server/.venv/bin/python" "$AIOS_HOME/intel/aios-ear-test.py" transcript.txt
```

Mission Control → **Capture** tab shows minutes today, queue, failures, last sync, phone heartbeat, active alerts and category bars.
You can also ask the Router *"what did Maya commit to?"*. It answers from the capture index with the local model only (the `capture` intent, which has no web access).

## Phone setup (about 10 minutes)

1. **Samsung call recorder:** open Phone → ⋮ → Settings → Record calls, and turn Auto record calls ON for all calls. Turn **Wi-Fi calling OFF**, because Samsung can't record those calls.
2. **Tailscale:** sign in, then turn on Android Settings → Network → VPN → Tailscale → **Always-on VPN**.
3. **Install the APK:** copy `app-release.apk` to the phone. Allow "Install unknown apps" for My Files, then install it.
4. **Pair:** on the Mac, run `ear-admin pair phone` and scan the QR with the Android phone camera. It opens AIOS Ear and saves the server and token.
5. In the app, open the **Setup checklist** and tap *Grant* on every ✗. That covers the microphone, phone, call log, notifications, music & audio, **All files access**, and **battery unrestricted**.
6. Go to Settings → Battery → Background usage limits → **Never sleeping apps** and add AIOS Ear **and** Tailscale. Then go to Device care → **Auto restart / Auto optimization** and turn it OFF (F3). Re-check both after every One UI update.
7. Add the **Private mode** Quick Settings tile.
8. Tap **Start listening**. Make one test call, then check `ear-admin status` or the Capture tab.

After any reboot or app update, tap the **"Tap to resume listening"** notification. Android 14+ doesn't let an app start the microphone from the background. If you forget, the Mac sends an alert within 15 minutes during waking hours.

## Telegram (@your_aios_bot)

- **Hourly at :05 (07:30–23:30).** Each message has a status line (capturing / heartbeat / battery / backlog / rejects), what you talked about grouped into conversations, and new commitments. Every 2 hours it also includes a **plan for the next 2 hours**.
- **Meetings.**
  - Ambient conversations of 10+ minutes or with 2+ voices get minutes in `00-Inbox/Capture/Meetings/`.
  - laptop meetings are sent as minutes to Telegram as soon as they end.
- **Morning (07:45).** Today's top priorities, yesterday's to-dos (I owe / owed to me) and debrief, and during the soak a reliability line.
- **Alerts.** Anything in "no silent failures" below.

## The AIOS Ear app (UI)

`https://aios-host.your-tailnet.ts.net/ear/app/` is tailnet-only and needs a device token. The laptop app opens it in its own window and signs in automatically. In a browser, create a token with `ear-admin token create browser --kind ui`.

- **Today:** live status, minutes, and conversations (tap one for its summary, minutes, commitments and full transcript). Also the commitments to tick off, the debrief, and where the time went.
- **Ask:** questions about your own history, answered by the local model with cited sources: summaries, commitments, meeting minutes, transcripts and debriefs. There's no web access, and threads are kept.
- **To-dos, Meetings & calls, History, Status** (devices, pipeline, alerts), and **search** across all transcripts.
- **Server side:**
  - `server/ear/app_api.py`, `server/ear/static/index.html`;
  - conversation summaries in `server/ear/convo.py`, refreshed hourly and on demand;
  - a transcript full-text index (`transcript_fts`) inside Capture-Private.

## The long-term layer (v2, 2026-09-23)

Based on how Omi, NeoSapien and Bee turn capture into analysis, but fully local.

| # | Feature | Where |
|---|---|---|
| 1 | **People.** Each person has a profile: time together, open loops both ways, topics, and a cached relationship brief. You **name a voice once** in a conversation ("Who is speaking?"). The voice is learned, and every stored transcript whose speaker embedding matches is re-labelled. Diarization then recognises named people automatically. | `ear/people.py`, `diarize.py` (per-speaker embeddings in transcripts), app → People |
| 2 | **Memory.** Durable facts about the user are extracted per conversation. You confirm or reject them in the app, and confirmed facts ground Ask, briefs and plans. | `ear/facts.py`, app → Memory |
| 3 | **Ask v2.** A local tool-using agent (qwen3.6 tool calling) with: meaning-based search (`nomic-embed-text` vectors over summaries, transcript windows and facts), conversations by date or person, full transcripts, commitments, facts, person, time breakdown, goals and calendar. It cites record ids, uses no web tools, and falls back to v1 retrieval. | `ear/agent.py`, `ear/brain.py` (vectors) |
| 4 | **Goals.** Each goal has a horizon, a target date, linked categories and keywords. Progress is measured as time talking plus time on the Mac, day by day, plus the commitments that serve it. | `ear/goals.py`, app → Goals |
| 5 | **Proactive follow-ups.** Spoken deadlines are resolved to dates ("by Friday", "kal", "ek haphta"). Overdue and waiting-on items go to Telegram and Insights. **Pre-meeting briefs** arrive 15 minutes before a calendar event, from the Mac's calendars (EventKit) or `calendar.ics_urls`. | `ear/nudge.py` (LaunchAgent every 10 min), `brain.resolve_deadline` |
| 6 | **Insights inbox.** Holds follow-ups, briefs, relationships gone quiet, evening patterns, and the Sunday weekly review (goal-aware). | app → Insights |
| 7 | **Mac activity timeline.** Frontmost app and window title every 15 s, idle excluded, never screenshots. It is categorised by rules plus the local model, and feeds goals and time. You can turn it off from the Mac menu. | `ear/activity.py`, Mac `ActivityTracker.swift` |
| 8 | **Brain map** (people, projects and topics by shared conversations) and **minutes templates** per category. | app → Brain map; `templates:` in `ear.yaml` |

To-dos now keep the spoken deadline *and* a resolved `due_date`. Extraction excludes routines, how-to steps, hypotheticals and anything dictated to an AI.

## AIOS Ear for Mac (meetings on the laptop)

`mac/` is a Swift menu-bar app, universal and requiring macOS 13+. Build it with `mac/build-app.sh`, then deliver it with `ear-admin pair-mac`, which sends it by Taildrop to `my-laptop` and to Telegram.

- **Mic:** it is **never** put into Apple voice-processing mode. v1.0.0 did that, and it muted the user's voice inside meetings on 2026-09-23. **Kill switch:** set `mac.capture_enabled: false` in `ear.yaml` and the laptop stops within ~60 s.
- **Recording:** it records your **mic (left channel, plain shared tap; echo is removed on the server)** and the **meeting's system audio (right channel)** as 16 kHz AAC and uploads 5-minute chunks as `source=meeting`.
- **Auto-start (macOS 14.2+):** recording starts when Zoom, Teams, Meet in a browser, FaceTime, Slack, WhatsApp, Webex or Discord uses the mic. It stops 20 s after they release the mic. You can also start, stop or pause from the menu.
- **Server side:** each channel is transcribed separately. The mic channel is labelled the user, and the system channel goes through speaker ID. Echo duplicates are dropped. Segments are re-timed from speech regions, because whisper.cpp 1.8.4's VAD doesn't map timestamps back.
- **First run on the laptop:** unzip, right-click `install.command` → Open, then allow **Microphone** and **Screen & System Audio Recording**, and reopen the app.

## WhatsApp / Meet calls on the phone (Cube ACR)

Samsung's recorder can't record internet calls. **Optional (paid): Cube ACR** can:
1. Install Cube ACR and its **App Connector** from the Galaxy Store.
2. Enable it for WhatsApp / Meet / Telegram.
3. Keep its default save folder (`CubeCallRecorder/All`).

AIOS Ear (v1.0.2+) ingests those files like Samsung call recordings: the app is detected from the name (`direction=voip:whatsapp`), and the original is deleted after upload. Until Cube is set up, internet calls are logged as `internet_call` gaps. Recording people needs their consent where the law requires it.

## Stage 5 hardening

- **The 7-day soak** starts 2026-09-24 (`soak.started`). Each morning shows day N/7: % of waking time capturing, % explained pauses, % **unexplained** (the silent-failure metric), rejects, failures, and upload lag. Day 7 gives a PASS/FAIL verdict. Run it by hand with `ear-soak report --days 7`.
- **Nightly (23:50):**
  - an encrypted DB backup (`Capture-Private/db/backups`, keeping 7);
  - log rotation at 20 MB;
  - disk-space alerts below 20 GB;
  - a check that the whisper models are present.
- **Speaker ID:** it uses multiple voiceprints — a clean recording plus phone far-field audio. Add more with `ear-admin enroll --chunks <id> …`. Threshold 0.80: your clips score 0.83–0.98, other voices 0.45–0.71.
- **Short-clip language detection:** clips under 30 s are decoded as both English and Hindi, and the more confident result is kept. A failed decode gets one last try in the other language.
- **Quiet noise handling:** noise blips become `no_speech`. Single rejections appear in the hourly status line, and a burst of 3 or more in an hour raises an alert.

## Transcription model (changed 2026-09-23)

The main model is now **Oriserve Whisper-Hindi2Hinglish-Prime**, a large-v3 fine-tune under Apache-2.0. I converted it to GGML myself: `Vault/models/whisper/ggml-hinglish-prime.bin`, from the official Hugging Face repo via `Vault/models/convert/convert-bf16.py`. It runs with `-l en` and writes Hinglish in Roman script.

On the user's real audio it beat large-v3-turbo, which *translated* Hinglish into English and looped on noisy rooms. It also beat plain large-v3, which output Devanagari or Urdu script. Its only English weakness is lower-cased names.

- **Second-attempt model:** plain large-v3.
- **whisper.cpp:** 1.9.4.
- **Diarization:** runs in a killable subprocess with a timeout. It once hung the worker.
- **Retries:** failed jobs retry after 1, 5 and 15 minutes.

## Rules the code enforces

- **Transcripts only.** The phone deletes a chunk only after the server replies `202 {sha256_ok:true}`. The Mac keeps audio only until the transcript passes the F5 gate. During the pilot (until `retention.pilot_until`, 2026-10-07), passed audio is quarantined encrypted for 72 h, then deleted automatically. Every deletion is logged in `events`.
- **The F5 gate** checks five things: an empty transcript, avg log-prob, compression ratio, 4-gram looping or repeated segments, and stock hallucination phrases. It also checks that words-per-minute are in human range and that timestamps and duration agree. If a chunk fails, it is re-run once with large-v3, beam 5 and a no-speech threshold of 0.8. If it still fails, the chunk stays in quarantine indefinitely and an alert is sent. Nothing is published from it.
- **Raw transcripts never enter Vault.** Notes link by `capture:<id>` only. `/v1/query` refuses anything that isn't a true loopback caller, including requests proxied through `tailscale serve`.
- **No silent failures.** Alerts cover all of these: heartbeat stale for more than 15 minutes, not capturing for more than 15 minutes during waking hours (07:30–23:30 IST), phone backlog over 2 h, transcription backlog over 4 h, worker dead, Vault unmounted (ingest then returns 503), gate failures, and failed rollups. Each goes to Telegram, a macOS notification, `aios-ear.log`, and Mission Control.

## Stage status (2026-09-23)

| Stage | Built | Verified here | Still needs you |
|---|---|---|---|
| 1 Server | ✅ | ✅ test m4a → gated transcript → distilled note; raw in Capture-Private; audio quarantined 72 h; NATS events; silent / noise / looping files rejected + alerted; bad sha → 422; Vault unmounted → 503 + alert | Your own test m4a · fix Telegram token |
| 2 APK ambient | ✅ | ✅ on API 37 emulator: FGS mic, VAD → AAC → AES-GCM → upload → phone deletes after 202; heartbeat; private mode; force-stop → Mac alert in 11 min | One real workday on the Android phone: loss via *Verify zero-loss*, battery %, minutes |
| 3 Calls | ✅ | ✅ emulator: Samsung-named recordings (name + number) ingested, transcribed, call note written, original deleted; call pauses capture (in_call gap); unrecorded call → gap | 5 real calls + §9 matrix (Bluetooth, SIM 1/2, >60 min, conference) |
| 4 Intelligence | ✅ | ✅ speaker ID (enrolled 0.98 vs 0.37), commitments with verbatim deadlines, daily to-dos / debrief / time / weekly, Capture panel, Router `capture` intent | Enroll your voice; a real meeting |
| 5 Hardening | ✅ | ✅ Mac app builds (universal, macOS 13+) and launches; two-channel meeting pipeline verified (echo removed, correct order, minutes); Cube ACR ingest verified on emulator; soak report + nightly housekeeping running | Install Mac app + grant permissions; decide on phone VoIP (Cube ACR is paid — see options); let the 7-day soak run (verdict ~1 Oct) |

## MCP connector (use AIOS Ear from Claude and other AI tools)

`ear/mcp_server.py` exposes AIOS Ear over MCP (streamable HTTP). It runs as LaunchAgent `dev.aios.aios-ear-mcp` on 127.0.0.1:8831 and is published tailnet-only by `tailscale serve` at:

    https://aios-host.your-tailnet.ts.net/ear-mcp/mcp

- **Auth:** a bearer token of kind `mcp` (or `ui`). Mint one per client with `bin/ear-admin mcp-token <client>`, which prints the Claude Code and Claude Desktop setup lines. Revoke it with `ear-admin token revoke mcp-<client>`. Phone and desktop capture tokens are rejected.
- **Tools (16):**
  - `aios_ear_status`, `get_daily_summary`, `list_conversations`, `get_conversation`, `search`, `ask`
  - `get_commitments`, `set_commitment_done`
  - `get_people`, `get_person`, `get_facts`, `add_fact`, `get_goals`, `get_insights`
  - `get_time_breakdown`, `get_calendar`
- **Privacy:** `mcp.allow_transcripts: false` (the default) returns no raw transcripts. `get_conversation` returns only the summary and commitments, `search` skips transcript passages, and `ask` runs the local agent without transcript tools. Writes (marking a to-do done, adding a fact) are controlled by `mcp.allow_writes`.
- **Audit:** every call is logged to `events` as `mcp_call`.
- **Reach:** only devices on the tailnet can connect (Claude Code, Claude Desktop through `mcp-remote`, Cursor and others). claude.ai web and mobile connectors call from Anthropic's cloud, so they cannot reach this server. That would need a public endpoint, which the brief forbids.
- **Client setup:** the tokens and setup lines for the current clients are in `/Volumes/Vault/Capture-Private/keys/mcp-connect.txt`.

## Recovering on its own after power cuts and crashes

Tested on 2026-09-23 after a real power cut: the home server Mac was back with everything green in about 5 minutes. Recovery happens in layers:

| Layer | What does it |
|---|---|
| Power returns, so the Mac boots | `pmset autorestart 1` |
| Boot, so a user session starts | Auto-login as `owner`, which requires FileVault off. Capture-Private is still encrypted with its own key. |
| Session, so services start | LaunchAgents with `RunAtLoad`, plus `KeepAlive` for long-running services |
| Services came up, but something is hung, unmounted or missing | **`bin/ear-guardian`** runs every 60 s (`dev.aios.aios-ear-guardian`) |
| The guardian itself dies | `ear-server`'s watchdog raises a Telegram alert (`guardian_dead`) if the guardian has not run for 10 min |
| The home server Mac stays off | The phone app (1.0.3+) shows "home server Mac unreachable" after 30 min. Recordings wait on the phone. |

The guardian checks 11 things and repairs each one:

| Check | Repair |
|---|---|
| Vault drive | None; it alerts |
| Capture-Private mounted | Re-runs `ear-mount` |
| AIOS Ear agents and the router and Tailscale watchdogs loaded | Loads them |
| NATS | Starts it only if it is not running. A running bus is never restarted. |
| Ollama | Starts or restarts it |
| Ear server `/v1/health` | Restarts it |
| Worker heartbeat (stale after 25 min) | Restarts it; it requeues orphaned jobs |
| MCP connector | Restarts it |
| `tailscale serve` routes `/ear` and `/ear-mcp` | Re-adds them, tailnet only |
| Docker Desktop | Opens it; containers return through their restart policies |
| Disk space | None; it alerts |

After a reboot the guardian also:
- runs the hourly and daily jobs whose scheduled times passed while the Mac was off;
- sends one Telegram report ("⚡ home server Mac restarted … N/N checks green").

**Circuit breaker:** after 3 failed repairs in 30 min, the guardian stops retrying that check and sends one alert.

**Files:** the state is in `~/ai/autostart/logs/aios-ear-guardian.state.json` and the log is in `aios-ear-guardian.log` in the same folder. Run `/usr/bin/python3 server/bin/ear-guardian -v` to see all checks.

**Not covered by software:** a long power cut, or brief flickers that reboot the Mac repeatedly (a risk to the Vault drive). The fix is a UPS. See the recommendation to the user.

## To-dos: who said what to whom (v2, 2026-09-24)

`ear/todos.py` replaces the old approach, which asked each chunk "what did the user commit to?" and so pushed every action item into the user's lists.

1. **Script.** The whole conversation becomes numbered lines. Each line's speaker comes from voice identification, never from the model. Unnamed voices are matched across chunks by their voice embedding, as `Speaker 1`, `Speaker 2` and so on.
2. **Map, then extract.** The model first describes who is present and who is talking to whom. It then lists every action item by anyone, with the evidence line, who the line was said to, its kind (promise, request, assignment, self_todo, plan, dictation_to_ai or report_about_others) and whether it is immediate.
3. **Deterministic ownership,** based on the real speaker of the evidence line:
   - the user's to-do: the user said it, or someone asked it of the user directly.
   - Owed to the user: someone promised it to the user, or the user asked or assigned it.
   - Anything else goes to `commitments_other` and appears in the meeting minutes as "Other people's action items", never in the user's lists.
   - Immediate items (things that are over by the time anyone reads a to-do list) and instructions to an AI are dropped.
4. **Verification.** A second, strict pass re-reads each item with the lines around it and rejects wrong-person items and non-commitments.
5. **Feedback.** The **Not mine** and **✕** buttons in the app, and the MCP `reject_commitment` tool, store the correction in `todo_feedback`. Recent corrections are shown to the extractor as examples to avoid.

When it runs:
- per chunk, right after transcription, for a fast first version;
- per conversation, once the conversation ends (in `convo.summarize`). This replaces the chunk-level rows.
- Meeting minutes run the conversation pass first, then append owner-checked sections.
- The daily rollup reads the stored commitments.

**Laptop mic in meetings.** The laptop mic also hears the meeting through the speakers (echo) and people in the room. Every mic line is scored against the user's voiceprint:
- 0.85 or higher: the user.
- Below 0.78: another voice, labelled `Room speaker X` or the recognised name.
- In between: follows the voice cluster.
- Echoed sentences are trimmed.

**Silent call recordings** (for example Cube ACR without its App Connector) are detected by peak level and reported once as `silent_call_recording`, instead of vague quality-gate failures.

Backfill: `.venv/bin/python -m ear.todos backfill 14`. Dry run for one conversation: `.venv/bin/python -m ear.todos conv <id> --dry`.

## All devices, Rewind and a memory that learns (v3, 2026-09-26)

Everything below runs on the home server Mac with the local models only. Screens, transcripts and the media diary are
never exposed to MCP or any web-enabled agent. MCP gets summaries, chapters, the diary and categories only.

**Four devices, one timeline** (`activity` table, one lane per device):
- **laptop** (AIOS Ear for Mac 1.5): records meetings (mic + system audio), screen memory all day while active, app/window activity, names from the meeting screen, iPhone Screen Time upload.
- **home server Mac**: screen memory and activity only, never the microphone (`mac.screen_only_devices: [studio]`).
- **Android** (1.0.5+): ambient audio and calls, plus foreground apps (`UsageStatsManager`) and what is playing (`MediaSessionManager`).
- **iPhone**: app usage from Screen Time "Share Across Devices", which syncs to a Mac. The Mac app, with Full Disk Access, uploads the Biome `App.InFocus` files, and `ear/screentime.py` parses them (vendored `ccl_segb`, MIT).

**Screen memory and Rewind** (`ear/screens.py`, Rewind page):
- Each Mac saves one frame per active minute (OCR text, window title, URL, JPEG).
- Excluded: password managers, banking and payment pages, private windows, the lock screen and idle time.
- Images are deleted after 30 days (`screen.keep_image_days`); text and timeline stay.
- Rewind shows the day as device lanes plus 🎬 Watched and 🗣 Talk. Click any minute, then use ← / →.

**Reviews** (`ear/review.py`, Reviews page and Telegram):
- The day is built minute by minute across all devices: meetings > work > messaging > media.
- Evening review at 23:50, morning brief, weekly review on Sunday.
- Figures are pre-formatted, so the model never does arithmetic.

**Topic chapters** (`ear/chapters.py`):
- Conversations of 12+ minutes and 800+ words are split into 3–10-minute topics.
- Each topic has a title, a summary, decisions, numbers said out loud and open questions. Each point cites its transcript lines (↗ jumps to them).
- Uncited points are dropped. Numbers must appear in the cited lines.
- Speakers per chapter are read live from the transcript, so renames show immediately.
- Built when the Studio is idle; a rename rebuilds them.

**Dated memory** (`ear/memory.py`, Memory page):
- Facts carry `valid_from` / `valid_to`.
- A new fact is compared with similar ones. It either *reinforces* one (mention count + days seen), *replaces* one that changed (the old one is kept as history), or is added.
- Nightly diary: 5–20 dated observations per day, with priority and people, from summaries, chapter decisions and to-dos.
- Nightly reflector:
  - merges near-duplicates;
  - auto-confirms facts heard in 3+ conversations on 2+ days;
  - fades one-off pending facts after 30 days;
  - drops low-priority diary lines after 45 days.
- Sunday: 5 check-in questions in the app (Yes / No / Changed…).

**Search** (`ear/brain.py`):
- `qwen3-embedding:0.6b` (multilingual: Hindi, Hinglish, English), plus BM25 over the same passages, fused by reciprocal rank.
- Indexes transcript passages, summaries, facts, chapters and the diary.
- A model change re-embeds in the background (`brain.reembed`). Passages of conversations that no longer exist are pruned.

**Media diary** (`ear/media_diary.py`):
- Evidence from phone apps, phone playback, Mac screens and what the phone mic heard is grouped into sessions.
- The model labels each session: reels / series / movie / video / podcast / music, title (only when written or unmistakable), genre, language, topics.
- Shown in Reviews (🎬 What you watched), Rewind and Ask (`media_diary`, local only).

**Anticipation** (`ear/anticipate.py`):
- "🔮 Likely today" on the Today page and in the morning brief: recurring meetings, people usually seen on this weekday with the open loops both ways, due items, and habits (late-night reels).
- The evidence is quoted ("2 of the last 3 weekdays").
- Each prediction is scored at night.

**Quality score** (`ear/quality.py`, Status page, Sunday Telegram line):
- To-do precision (from Not mine / ✕), share of speech with a real name, speaker fixes, a leave-one-out voice check over named voice samples, transcripts accepted, facts right, and predictions that came true.
- Stored weekly, so a regression shows up as a drop.

**Voices and people** (`ear/voices.py`, `ear/people.py`):
- A call's contact is named from the call itself; meeting voices are learned from the names on the meeting screen.
- Recurring unknown voices (3+ conversations on 2+ days) become "Who is this?" cards with listen clips.
- Duplicate people ("Maya" / "Maya") are merged phonetically or from "Same person?" cards.

**Housekeeping and cleanup:**
- The worker does idle-time work only when the queue is empty: chapters, today's media labels (hourly), re-embedding.
- Phone clips where both models hear no words count as silence, not gate failures.
- Duplicate meetings from two Mac apps are skipped (and were cleaned up retroactively).
- Overdue nudges ignore throwaway deadlines ("in 5 minutes", "abhi") and anything more than 14 days old.

Useful commands (from `server/`):
```
.venv/bin/python -c "from ear import chapters; chapters.build('<conv id>', force=True)"
.venv/bin/python -c "from ear import memory; memory.observe_day('2026-09-25'); print(memory.reflect())"
.venv/bin/python -c "from ear import media_diary; media_diary.label('2026-09-25', force=True)"
.venv/bin/python -c "from ear import anticipate, json; print(anticipate.likely('2026-09-28', store=False))"
.venv/bin/python -c "from ear import quality; print(quality.line(quality.report(7)))"
.venv/bin/python -c "from ear import brain; print(brain.reembed(1000), brain.prune_vectors())"
```

## Understanding, not just recording (v4, 2026-09-28)

An audit of a real weekend showed the gaps: a family member labelled as a colleague, resume tips filed as tasks owed
to the user, the same to-do three times and never closed, an hourly Telegram that said "no new conversations", and reviews
full of generic coaching ("reduce talk time by 20%"). v4 adds understanding and a learning loop:

- **Life model** (`ear/lifemodel.py`, config `owner`): who the user is, who each person is to him (colleague / family /
  candidate …, confirmed or inferred) and what is going on (active threads). Every summary, to-do pass, thread
  assignment and brief reads it first.
- **Threads** (`ear/threads.py`, Threads page, Ask `list_threads`/`read_thread`, MCP `get_threads`): the ongoing matters
  followed across conversations ("October batch timings", "CRM leads deleting", "Hiring a new mentor"). Each has a
  dated timeline (decision / update / problem / next / question / done, linked to the conversation), a current state
  ("where it stands", active / waiting / blocked / done), next steps and its open to-dos. People pages show them.
- **To-dos that stay true** (`ear/todos.py`, `ear/loops.py`): advice/coaching is no longer a task owed to the user; vague
  offers are dropped; names are canonical and voice labels never appear in the text. Duplicates across conversations
  merge (×N). Every 2 h each open to-do is checked against what was said and seen on screen AFTER it: clear proof
  closes it ("✓ noticed done: 'plan bhej diya'"), likely proof asks in Teach, no deadline + no mention for 21 days →
  "someday".
- **Meeting recaps** (`ear/recap.py`): after a meeting, a WhatsApp-ready message (decided / who does what by when / open
  questions), sent once to Telegram and copyable in the app.
- **Teach** (`ear/teach.py`, Teach page): the few questions a day that make it fit the user's life — "Is this Maya?"
  (with a clip; *No* makes that voice a negative sample so it is never matched to her again), "Two different voices
  are both called Maya — same person?" (found by the quality check), "Who is Alex to you?", "Is this yours to do?",
  "Looks done — is it?". Answers train voices, relations and the to-do extractor.
- **Quieter, sharper messages**: the hourly digest sends only when something happened (finished conversations, new
  to-dos, a real problem); one morning brief (calendar + likely meetings with what to raise, do-first, waiting on
  others, stuck threads, Teach count); evening = what moved per thread, what got done, what's open tomorrow, one line of
  numbers; weekly = moved / stalled threads, promises kept vs slipped, time only compared with weeks that have data.
  No generic productivity advice anywhere.
- **Idle-time pipeline** (worker, when no recording is waiting, one unit at a time): chapters → threads → recaps →
  loops (2 h) → relation guesses + Teach questions (3 h) → media diary (1 h) → re-embedding.

## Connecting AI tools (2026-09-29)

App → **Connect AI**: pick the tool (Claude Code, Claude Desktop, Cursor, VS Code, Windsurf, Codex, other) and the
device → *Create key & setup*. Each connection gets its own key (shown once, revocable on its own, "last used" shown)
and the exact thing to paste. Three equivalent ways to authenticate (`ear/connect.py`, `ear/mcp_server.py`):
- one link with the key inside: `https://aios-host.your-tailnet.ts.net/ear-mcp/k/<key>/mcp`
- URL + header: `https://aios-host.your-tailnet.ts.net/ear-mcp/mcp` + `Authorization: Bearer <key>`
- `?key=<key>` on the URL
CLI: `ear-admin mcp-token <name>` prints the same. Works only from devices on the tailnet: Claude on the web/phone
(and Claude Desktop's "custom connector" dialog) connect from Anthropic's servers and cannot reach a private connector.
