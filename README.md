<p align="center">
  <img src="docs/assets/banner.svg" alt="AIOS: a personal AI operating system" width="100%" />
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-8b5cf6.svg"></a>
  <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-strict-3178C6?logo=typescript&logoColor=white">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white">
  <img alt="Ollama" src="https://img.shields.io/badge/LLMs-Ollama%20local--first-000000">
  <img alt="MCP" src="https://img.shields.io/badge/MCP-19%20tools-0ea5e9">
  <img alt="Obsidian" src="https://img.shields.io/badge/notes-Obsidian-7C3AED?logo=obsidian&logoColor=white">
  <img alt="Tests" src="https://img.shields.io/badge/tests-23%20passing-22c55e">
</p>

<h3 align="center">Your own AI chief of staff, running on a Mac you own, answering to nobody else's cloud.</h3>

<p align="center">
  AIOS is a personal AI operating system: a local-first LLM router, file-based agents you edit in Obsidian, an
  always-on scheduler and self-healing watchdog, and a private voice-capture pipeline that turns your day into
  transcripts, commitments and a daily debrief. Every piece runs on one always-on machine, reachable only over your
  private tailnet.
</p>

---

## See it in action

<p align="center">
  <img src="docs/assets/hero.png" alt="AIOS hero" width="100%">
</p>

### Demo video

<p align="center">
  <a href="docs/assets/demo.mp4"><img src="docs/assets/demo.gif" alt="AIOS demo: agents, an agent run with tools, the LLM router, the scheduler and the tests in a terminal" width="88%"></a>
  <br><sub>Screen recording (26 s). Click for the full-quality MP4. Real command output from the repo: listing agents, running one, routing a call, firing scheduled jobs and running the tests.</sub>
</p>

### Animated walkthrough

<p align="center">
  <a href="docs/assets/walkthrough.mp4"><img src="docs/assets/walkthrough.gif" alt="AIOS animated walkthrough" width="88%"></a>
  <br><sub>Feature walkthrough. Click for the MP4.</sub>
</p>

### Screenshots

<table>
<tr><td width="50%"><a href="docs/assets/aios-01-agents.png"><img src="docs/assets/aios-01-agents.png" alt="File-based agents"></a><br><b>File-based agents</b><br><sub>An agent is a folder of Markdown plus one config.json.</sub></td><td width="50%"><a href="docs/assets/aios-02-agent-run.png"><img src="docs/assets/aios-02-agent-run.png" alt="Running an agent"></a><br><b>Running an agent</b><br><sub>Tool allowlist enforced on every call; memory persists in memory.md.</sub></td></tr>
<tr><td width="50%"><a href="docs/assets/aios-03-router.png"><img src="docs/assets/aios-03-router.png" alt="The LLM router"></a><br><b>The LLM router</b><br><sub>One callLLM() for every model: routing decision, usage and cost returned.</sub></td><td width="50%"><a href="docs/assets/aios-04-scheduler.png"><img src="docs/assets/aios-04-scheduler.png" alt="Scheduler"></a><br><b>Scheduler</b><br><sub>Fires only due jobs; the last-run time is recorded before the call.</sub></td></tr>
<tr><td width="50%"><a href="docs/assets/aios-05-tests.png"><img src="docs/assets/aios-05-tests.png" alt="Tests"></a><br><b>Tests</b><br><sub>Router, agents and scheduler suites passing.</sub></td><td></td></tr>
</table>

### How it works

A request names a task profile, not a model. The router picks local Ollama or Claude, falls back on error, prices the call and logs it; agents sit on top and the scheduler keeps everything running.

```mermaid
sequenceDiagram
  participant U as You / scheduler
  participant A as Agent runner
  participant R as LLM router
  participant L as Local Ollama
  participant C as Claude (fallback)
  U->>A: run chief-of-staff "Plan my week"
  A->>R: callLLM(task profile, tools allowlist)
  R->>L: route by profile
  alt local fails
    R->>C: fall back (logged)
  end
  L-->>R: tool call: log_entry, remember
  R-->>A: tool_use
  A->>A: enforce allowlist, run tool, append memory.md
  A->>R: tool results
  R-->>A: final answer + cost
  A-->>U: answer
```

<sub>All media above was captured from a local run against seeded dummy data (fake names, `example.com` addresses). AIOS needs a local model server, so the recording uses a small local Ollama-compatible mock with canned replies; everything else (CLI, router, scheduler, tests) is the real code. The 'second brain' capture app (ear/) needs a phone and microphone and is not shown.</sub>

## Table of contents

- [See it in action](#see-it-in-action)
- [Why AIOS](#why-aios)
- [What is inside](#what-is-inside)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [The LLM router](#1-the-llm-router-router)
- [File-based agents](#2-file-based-agents-agents)
- [Scheduler and watchdog](#3-scheduler-and-watchdog-scheduler)
- [AIOS Ear: private capture](#4-aios-ear-private-capture-ear)
- [Local LLM setup](#local-llm-setup)
- [Obsidian as the second brain](#obsidian-as-the-second-brain)
- [Control panel: web, MCP, terminal, Telegram](#control-panel-web-mcp-terminal-telegram)
- [Running it always-on on a Mac](#running-it-always-on-on-a-mac)
- [Security and privacy model](#security-and-privacy-model)
- [Testing](#testing)
- [Project layout](#project-layout)
- [Known limits](#known-limits)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License and credit](#license-and-credit)

---

## Why AIOS

Most "AI assistants" are a chat box on someone else's server. AIOS is the opposite design: a small set of boring,
reliable services that live on hardware you control, use local models by default, and only reach for a cloud model
when a task truly needs it.

| | Typical cloud assistant | AIOS |
|---|---|---|
| Where models run | Vendor cloud, every request | Local Ollama first; cloud only as a logged fallback |
| Where memory lives | Vendor database | Plain Markdown in your Obsidian vault, plus Postgres or SQLite you own |
| How agents are defined | Hidden prompts in a dashboard | Folders of Markdown and one `config.json` you can diff, review and version |
| Network exposure | Public endpoints | Tailnet only; no public port, no third-party relay |
| Cost per month | Subscription plus usage | Electricity, plus whatever cloud calls you choose to allow |
| When something breaks | You find out from users | A watchdog repairs the chain and a guardian pings you on Telegram |

## What is inside

AIOS is a monorepo of four independent components. Use one, some or all of them.

| Component | Language | What it does | Status |
|---|---|---|---|
| [`router/`](router) | TypeScript | One `callLLM()` for every model. Routes by task profile to local Ollama or Claude, falls back on error, prices and logs every call | Tested (15 tests) |
| [`agents/`](agents) | TypeScript | File-based agents (identity, behavior, knowledge, memory) with a tool allowlist, handoffs and a CLI | Tested (10 tests) |
| [`scheduler/`](scheduler) | Node.js, zero deps | Minute-level job runner plus a watchdog that repairs Docker, Postgres, the web server and the tunnel in order | Tested (6 tests) |
| [`ear/`](ear) | Python, Swift, Kotlin | Always-on private capture: Android app and Mac app send encrypted audio to the home server, which transcribes, identifies speakers, extracts commitments and writes distilled notes | Runs in production on the reference setup |

## Architecture

```mermaid
flowchart LR
  subgraph Devices["Your devices (tailnet only)"]
    PH[Android phone<br/>AIOS Ear]
    LP[Laptop<br/>AIOS Ear for Mac]
    AI[Claude, Cursor, any MCP client]
  end
  subgraph Mac["Always-on Mac"]
    EAR[ear/<br/>ingest, transcribe, extract]
    RT[router/<br/>local-first LLM routing]
    AG[agents/<br/>file-based agents]
    SC[scheduler/<br/>jobs + watchdog]
    OL[(Ollama)]
    NB[(NATS JetStream)]
    VA[(Encrypted volume)]
    OB[(Obsidian vault)]
  end
  PH -- AES-GCM chunks --> EAR
  LP -- meeting audio --> EAR
  AI -- MCP --> EAR
  EAR --> NB --> EAR
  EAR --> VA
  EAR -- distilled notes --> OB
  AG --> RT --> OL
  RT -. fallback .-> CL[(Claude API)]
  SC --> AG
  SC -. repairs .-> EAR
```

The full diagram, the design rules and the event bus contract are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Design rules in one line each**

1. One job per service, each restartable on its own.
2. Services talk through files, a local database and a message bus, never through each other's memory.
3. Local model first; a cloud call is a decision that gets logged with its cost.
4. Raw audio and raw transcripts never leave the encrypted volume and are never readable by agents.
5. Anything that runs unattended must be able to tell you when it is broken.

## Quick start

New to this? Follow the [step-by-step guide](docs/STEP_BY_STEP.md). It starts from an empty computer.

**Requirements:** macOS 14+ on Apple Silicon (any always-on Mac works; 32 GB+ unified memory recommended for the larger
local models), Node.js 22+, Python 3.11+, [Ollama](https://ollama.com), and optionally [Tailscale](https://tailscale.com),
Docker and an Anthropic API key for cloud fallback.

```bash
git clone https://github.com/Adnanali5454/aios.git
cd aios
npm install
npm run typecheck
npm test                      # router + agents + scheduler

# local models
brew install ollama && ollama serve &
ollama pull qwen2.5:3b
ollama pull qwen3-embedding:0.6b

# talk to an agent
export ANTHROPIC_API_KEY=...  # optional; only used when a task routes to the cloud or local fails
npm run agent -- list
npm run agent -- run chief-of-staff "Plan my week from these open to-dos: ..."
```

Each component also works on its own; the sections below show how.

## 1. The LLM router (`router/`)

A single, provider-neutral call surface for every model in the system.

```ts
import { callLLM, MemoryStore, setRouterStore } from "@aios/router"

setRouterStore(new MemoryStore())        // or createPostgresStore(pool) for persistent rules and logs

const res = await callLLM({
  task: "fast-extraction",                // a task profile, not a model name
  callerId: "inbox-triage",
  messages: [{ role: "user", content: "Label this email: ..." }],
})
console.log(res.text, res.stopReason)
```

**How a call is routed**

1. `forceProvider` / `forceModel` on the call wins.
2. A global mode (`LLM_DEFAULT_MODE`) can pin everything to one provider.
3. Store rules override the built-in `DEFAULT_ROUTING` per task profile, so you can move a task from cloud to local
   without a deploy.
4. A local call that fails falls back to Claude, unless `LLM_FALLBACK_TO_CLOUD=false` or the caller forced local.

**What you get for free**

- Streaming (`streamLLM`) and a ready-made agentic tool loop (`runAgentLoop`).
- Token and cost accounting per call (`calculateCost`), written to the call log with caller, session, task and agent ids.
- A health probe for the local bridge (`checkBridgeHealth`).
- A storage interface (`RouterStore`) with an in-memory implementation and a Postgres one; the schema is in
  [`router/sql/schema.sql`](router/sql/schema.sql).
- Logging never blocks a response: a failed log write is swallowed, the answer is not.

## 2. File-based agents (`agents/`)

An agent is a folder. That is the whole idea.

```
agents/definitions/chief-of-staff/
├── identity.md     who the agent is and what it owns
├── behavior.md     how it works, what it must never do
├── knowledge.md    stable facts it needs
└── config.json     model preferences, tool allowlist, loop limit

~/.aios/agents/chief-of-staff/
├── memory.md       what it has learned (appended by the `remember` tool, trimmed automatically)
└── log/            one work log per day
```

Memory and logs stay out of this folder because it is a git checkout and they can hold private facts. If you point
`AIOS_AGENTS_DIR` at a folder of your own, they are kept there next to each agent; `AIOS_AGENT_STATE` overrides both.

```json
{
  "model_preferences": {
    "default": { "task_profile": "chat-with-tools" },
    "reasoning_tasks": { "task_profile": "reasoning" }
  },
  "tools_allowlist": ["log_entry", "remember", "read_log", "fetch_url"],
  "max_loops": 10
}
```

**Included agents:** `chief-of-staff`, `builder`, `content-producer`, `system-monitor`, `agent-manager`. Each is a
generic starting point; rewrite the Markdown to make it yours.

**Built-in tools**

| Tool | Purpose | Guard rails |
|---|---|---|
| `log_entry` | Append a line to the agent's work log | Per-agent file |
| `remember` | Save a durable fact to `memory.md` | Memory is trimmed to a size budget |
| `read_log` | Read recent log lines | Bounded tail |
| `transfer_to_agent` | Hand off to another agent | Handoff depth capped at 2, no loops |
| `fetch_url` | Read a web page | Blocks private, loopback and Tailscale addresses, also behind a redirect or a DNS name |
| `ask_ear` | Ask Ear about to-dos, promises, meetings and people | Same machine only, summaries only. An agent with this tool never gets `fetch_url`; an agent it hands work to, or that receives its answer, loses web access and cannot save anything for the rest of that run |

The runner enforces the allowlist on every tool call, not just at prompt time: a model that asks for a tool it was not
granted gets an error result, never the tool.

```bash
npm run agent -- run builder --reasoning "Review this architecture and list the top three risks: ..."
AIOS_AGENTS_DIR=~/Vault/90-System/Agents npm run agent -- list   # edit agents inside Obsidian
```

## 3. Scheduler and watchdog (`scheduler/`)

Two zero-dependency Node scripts meant to be run by launchd.

- **`scheduler.js`** reads `~/.aios/jobs.json` every minute and calls each due job's URL with a
  `Bearer $CRON_SECRET` header. Jobs can run every N minutes and be limited to days of the week.

  ```json
  [
    { "name": "agent-schedules", "url": "http://127.0.0.1:3000/api/cron/agent-schedules", "everyMinutes": 1, "timeoutSeconds": 60 },
    { "name": "weekly-review",   "url": "http://127.0.0.1:3000/api/cron/weekly-review",   "everyMinutes": 1440, "days": [0] },
    { "name": "morning-plan",    "agent": "chief-of-staff", "request": "Ask Ear what is due today and plan my day.", "at": "07:30", "days": [1, 2, 3, 4, 5] }
  ]
  ```

  A job with an `agent` runs that agent and saves its answer in `~/.aios/reports/`. `at` is a time on this machine's
  clock; after a sleep the job still runs up to three hours late.

- **`watchdog.js`** runs every two minutes and walks the dependency chain in order (Docker Desktop, the Postgres
  container, the web server, the tunnel, the public URL when one is configured in `~/.aios/watchdog.json`), repairing the
  *first* broken link. There is no point restarting a web server whose database is still down.

> Why JavaScript and not a shell script? macOS privacy controls (TCC) can stop a launchd-spawned `/bin/bash` from
> reading folders such as `~/Documents` while still allowing `node`. A shell watchdog can fail silently; this one does not.

## 4. AIOS Ear: private capture (`ear/`)

> [!IMPORTANT]
> **Consent first.** Recording conversations is regulated, and many places require every party's consent. AIOS Ear is
> built to capture *your own* day with the knowledge of the people around you. You are responsible for using it lawfully.

A complete pipeline from microphone to distilled notes, with no third-party cloud in the loop:

```
phone / laptop ─► VAD ─► AAC ─► AES-GCM chunk ─► tailnet HTTPS ─► ear-server
                                                                      │  NATS event
                                                                      ▼
  ear-worker: ffmpeg → whisper.cpp (large-v3-turbo) + Silero VAD → quality gate → re-run with large-v3 if needed
              → speaker ID (sherpa-onnx, your enrolled voice) → local LLM extraction (summary, category, commitments)
              → raw transcript to the encrypted volume (never agent-readable)
              → distilled note to the Obsidian inbox (linked by id)
  ear-daily:  to-dos, evening debrief, time report, Sunday weekly review, Telegram digest
```

**Highlights**

- **Android app** (Kotlin) with on-device voice activity detection, encrypted chunks, heartbeats and gap reporting, so a
  silent failure shows up as a gap rather than as a quiet day.
- **Mac app** (Swift) for meeting audio from the laptop.
- **Quality gate**: transcripts that look wrong (too short, repetitive, wrong language) are re-run on a larger model or
  quarantined for you to decide on, never silently kept.
- **Speaker identification** against your enrolled voiceprint so "I promised to..." is attributed correctly.
- **Commitment ledger**: promises and to-dos extracted from the day, with a full-text index.
- **Self-repair**: `ear-guardian` restarts stuck services and alerts you; `ear-soak` produces a reliability report.
- **19 MCP tools** so Claude, Cursor or any MCP client can search your day, ask questions with citations and work your commitments.

Setup, operations and every admin command are in [ear/README.md](ear/README.md).

## Local LLM setup

| Job | Suggested model | Why |
|---|---|---|
| Chat with tools, long-form, reasoning | A mixture-of-experts Qwen model (32k context variant) | Large-model quality with a small active parameter count, so it is fast on Apple Silicon |
| Fast extraction (classify, label, JSON) | `qwen2.5:3b` | Instant for high-volume structured output |
| Embeddings | `qwen3-embedding:0.6b` | Multilingual and small enough to re-embed everything in the background |
| Speech to text | whisper.cpp `large-v3-turbo`, re-run with `large-v3` | Fast first pass, accurate second pass only when the quality gate asks |
| Computer use | Claude (cloud) | Needs vision and long tool chains |

Practical lessons baked into the code: send `think: false` for product calls so reasoning models do not spend the whole
budget thinking out loud; keep the main model loaded between calls; and let background capture work defer while a very
large model is loaded instead of fighting it for memory. Full guide: [docs/LOCAL_LLMS.md](docs/LOCAL_LLMS.md).

## Obsidian as the second brain

AIOS writes plain Markdown with predictable frontmatter into an Obsidian vault, so every summary, call note and daily
debrief is searchable, linkable and yours forever. Agents can live in the vault too: point `AIOS_AGENTS_DIR` at a vault
folder and edit an agent's personality in the same app you take notes in.

The suggested vault layout, the exact frontmatter AIOS writes, Dataview queries and a privacy checklist are in
[docs/OBSIDIAN.md](docs/OBSIDIAN.md).

## Control panel: web, MCP, terminal, Telegram

| Surface | What you can do |
|---|---|
| **Web app** (served by `ear-server`, tailnet only) | 13 pages: Status, Ask, To-dos, Meetings & calls, People, Threads, Memory, Goals, Teach, Reviews, Brain map, History, Connect AI tools |
| **MCP** (`ear-mcp`) | 19 tools for any MCP client, such as `get_daily_summary`, `search`, `ask`, `get_commitments`, `get_people`, `get_timeline`; read-only keys available |
| **Terminal** | `ear-admin` (status, pairing, retries, voice enrollment), `aios-agent` (agents), `node scheduler/*.js` |
| **Telegram** | Hourly digest, evening debrief, weekly review and alerts from the guardian |

Details: [docs/CONTROL_PANEL.md](docs/CONTROL_PANEL.md).

## Running it always-on on a Mac

1. Turn on *Start up automatically after a power failure* and disable sleep in System Settings.
2. Install Tailscale and run `tailscale serve` for the ear server so it is reachable only from your devices.
3. Install the LaunchAgents: `AIOS_HOME=$PWD/ear ear/server/install-launchd.sh` (substitutes paths, then bootstraps each
   plist). Add launchd entries for `scheduler/scheduler.js` (every minute) and `scheduler/watchdog.js` (every two minutes).
4. Put the capture store on an encrypted APFS volume or sparsebundle and keep its key in the login Keychain.
5. Set up a Telegram bot token so the guardian has somewhere to shout.

## Security and privacy model

- **No public surface.** Every endpoint binds to loopback or the tailnet. There is nothing to port-scan.
- **Encrypted in transit and at rest.** Audio chunks are AES-GCM encrypted on the device; the capture store is an
  encrypted volume.
- **Short-lived audio.** Audio is deleted once transcribed and verified; only transcripts persist.
- **Agents read distilled notes only.** Raw transcripts sit behind a boundary agents cannot cross.
- **Allowlisted tools.** Agents can only call the tools in their `config.json`; `fetch_url` refuses private addresses.
- **Secrets stay out of git.** Tokens live in environment variables or the macOS Keychain. See [SECURITY.md](SECURITY.md)
  to report a vulnerability.

## Testing

```bash
npm run typecheck                                   # router + agents, strict TypeScript
npm test                                            # 15 router + 10 agents + 6 scheduler tests
python3 -m py_compile $(git ls-files 'ear/**/*.py') # every Python module compiles
```

The Swift Mac app (`ear/mac`, `swift build`) and the Android app (`ear/android`, `./gradlew assembleRelease`) build with
their own toolchains.

## Project layout

```
aios/
├── router/        @aios/router: callLLM, streamLLM, routing, pricing, call log, stores, agent loop
├── agents/        @aios/agents: definitions/, runner, tools, CLI
├── scheduler/     scheduler.js, watchdog.js, schedule.js, jobs.example.json, tests
├── ear/
│   ├── server/    FastAPI ingest, worker, daily jobs, MCP server, launchd plists, config/ear.yaml
│   ├── android/   Kotlin capture app
│   ├── mac/       Swift capture app
│   └── intel/     extraction test CLI and a synthetic sample transcript
└── docs/          ARCHITECTURE, LOCAL_LLMS, OBSIDIAN, CONTROL_PANEL
```

## Known limits

Being upfront saves you time:

- **Mac first.** The always-on setup is built and tested on macOS 14+ with Apple Silicon. Linux server support is on the roadmap.
- **Local models need memory.** 32 GB+ of unified memory is recommended for the larger models; the small `qwen2.5:3b` runs on less.
- **AIOS Ear records audio.** Only record people who know and agree. Recording laws differ by country and state, and following them is your job.
- **No one-command installer yet.** Setup is a few manual steps (see Quick start).
- **Cloud fallback is optional.** Without an Anthropic key, tasks that fail locally simply fail.

If something here blocks you, [open an issue](https://github.com/Adnanali5454/aios/issues). Real feedback decides what gets built next.

## Roadmap

- One-command installer for a fresh Mac (Ollama, LaunchAgents, Tailscale serve, encrypted volume).
- Linux support for the server side (systemd units instead of launchd).
- A shared web control panel for router rules, the call log and agent runs.

## Contributing

Issues and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first; keep changes small, tested and free
of personal data (use invented people and `example.com` addresses in fixtures).

## License and credit

Released under the [MIT License](LICENSE).

**Copyright © 2026 Syed Ali Adnan.** You are free to use, modify and distribute this project, including commercially. The MIT
License requires that the copyright notice and license text stay with every copy or substantial portion. If you build on
AIOS, please credit **Syed Ali Adnan** with a link to [github.com/Adnanali5454](https://github.com/Adnanali5454) in your README or about page.
