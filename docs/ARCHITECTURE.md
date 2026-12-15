# Architecture: an AI operating system on one always-on Mac

AIOS is a set of small, boring, reliable services on a single Mac that stays on. Each one does one job, they
talk through files, a local database and a message bus, and every one of them can be restarted on its own.

```mermaid
flowchart TB
  subgraph Devices["Your devices (tailnet only)"]
    PH[Android phone<br/>AIOS Ear app]
    LP[Laptop<br/>AIOS Ear for Mac]
    BR[Browser / Claude / Cursor<br/>via MCP]
  end

  subgraph Mac["Always-on Mac"]
    direction TB
    subgraph Capture["ear/ (Python)"]
      S[ear-server :8830<br/>FastAPI ingest + app UI]
      W[ear-worker<br/>whisper.cpp, VAD, speaker ID]
      D[ear-hourly / ear-daily<br/>digests, to-dos, debrief]
      M[ear-mcp :8831<br/>19 MCP tools]
      G[ear-guardian<br/>self-repair]
    end
    subgraph Brain["router/ + agents/ (TypeScript)"]
      R[LLM router<br/>local first, Claude fallback]
      A[File-based agents<br/>chief of staff, builder, ...]
    end
    subgraph Ops["scheduler/ (Node, zero deps)"]
      SC[scheduler.js<br/>every minute]
      WD[watchdog.js<br/>every 2 minutes]
    end
    O[(Ollama<br/>Qwen, embeddings)]
    N[(NATS JetStream<br/>event bus)]
    V[(Encrypted volume<br/>Capture-Private)]
    OB[(Obsidian vault<br/>distilled notes)]
  end

  PH -- AES-GCM chunks over Tailscale --> S
  LP -- meeting audio --> S
  BR -- MCP over tailnet --> M
  S --> V
  S -- capture events --> N
  N --> W
  W --> O
  W --> V
  D --> OB
  D -- Telegram --> PH
  A --> R --> O
  R -. on error .-> CL[(Claude API)]
  SC -- HTTP, Bearer secret --> A
  WD -. repairs .-> S
  G -. repairs .-> W
```

## Design rules

1. **Local first, cloud by exception.** Everyday model work runs on Ollama on the Mac. Claude is the fallback
   when the local model is down, and the default only for jobs that need it (computer use). The router logs
   every call with its cost so the trade-off is visible.
2. **Raw stays private, distilled travels.** Audio and raw transcripts live on an encrypted volume and are never
   shown to an agent with internet access. What leaves that volume is distilled: summaries, to-dos, facts,
   each linked back to its source by id.
3. **Untrusted input is data.** Transcripts, emails, web pages and window titles are wrapped as data in every
   prompt. Models are told, and tests check, that instructions inside them are ignored.
4. **Everything recovers by itself.** launchd restarts every process. The guardian and the watchdog check each
   link of the chain in order (disk, Docker, database, app, tunnel, models, routes) and repair the first broken
   one, with a cooldown so a flapping service is not restarted in a loop. Power cuts are a tested scenario.
5. **Humans approve irreversible actions.** Agents draft. Sending, posting, deleting and paying need a person.
6. **Plain files beat clever storage.** Agents are Markdown folders. Notes land in an Obsidian vault. Config is
   YAML and JSON. You can read, diff and back up all of it.

## Components

| Folder | Language | What it does | Runs as |
|---|---|---|---|
| `router/` | TypeScript | `callLLM` / `streamLLM` across Ollama and Claude, per-task routing rules, runtime modes (`force-local`, `force-cloud`, `dry-run`), cost telemetry, a tool-using agent loop | a library |
| `agents/` | TypeScript | Loads agents from Markdown folders, offers only their allowed tools, supports hand-offs between agents, writes logs and memory | CLI or library |
| `scheduler/` | Node.js | `scheduler.js` fires due HTTP jobs from `jobs.json`; `watchdog.js` keeps Docker, database, app and tunnel alive | launchd every 1 and 2 minutes |
| `ear/server` | Python | Capture ingest, transcription, speaker ID, extraction, digests, memory, MCP server, app UI | 8 LaunchAgents |
| `ear/android` | Kotlin | Always-on mic capture with VAD, call-recording ingest, encrypted upload, heartbeats | Android foreground service |
| `ear/mac` | Swift | Meeting capture, active-speaker detection, screen memory (on-device OCR), calendar sync | menu-bar app |

## The capture pipeline in one breath

Phone mic → Silero VAD → AAC → AES-GCM chunk → HTTPS over Tailscale → `ear-server` writes it to the encrypted
volume and publishes `aios.capture.android.ambient` on NATS → `ear-worker` decodes with ffmpeg, transcribes with
whisper.cpp, gates quality (log-probability, compression ratio, repeated n-grams, words per minute, stock
hallucination phrases), re-runs a larger model if needed, identifies speakers against enrolled voiceprints,
then asks the local model for a summary, a category and commitments → distilled notes go to the Obsidian vault
→ hourly and daily jobs build digests, to-dos and a debrief and send them to Telegram.

## Event bus

NATS JetStream carries one envelope shape (`ear/server/aios/envelope.py`): `source`, `type`, `subject`,
`payload`, `sensitivity` (`public` | `internal` | `secret`), `id`, `ts`. Capture events live in their own stream
(`AIOS_CAPTURE`, 30-day retention) with content-hash deduplication, so a retried upload is never processed twice.

## Network

Nothing is exposed to the public internet. The phone, laptop and MCP clients reach the Mac through
`tailscale serve` on the tailnet only (never Funnel). The server also treats any request carrying proxy headers
as remote, so loopback-only admin routes cannot be reached through the tunnel.
