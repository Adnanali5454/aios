# The control panel

There are three ways to operate AIOS, from most to least visual.

## 1. The AIOS Ear app (web UI)

Served by `ear-server` at `https://<your-mac>.<tailnet>.ts.net/ear/app/` (tailnet only, device token required).
The Mac app opens it in its own window and signs in automatically.

| Page | What it is for |
|---|---|
| **Status** | Minutes captured today, queue, failures, last sync, phone heartbeat, active alerts |
| **Ask** | Questions over your own records, answered by the local model with citations like `[conv:…]` and `[todo:12]` |
| **To-dos** | Commitments from conversations, both directions (what you owe, what you are owed), with due dates and sources |
| **Meetings & calls** | Minutes from a template chosen by category; per-person call history |
| **People** | Who you talk to, time together, open loops both ways, voice enrolment |
| **Threads** | Ongoing matters (projects, hiring, operational issues) and where each stands |
| **Memory** | Durable facts with valid-from and valid-to, so changed facts replace old ones instead of contradicting them |
| **Goals** | Goals with 7-day progress from time in conversation and on screen |
| **Teach** | A few questions a day that make the system fit your life: "Is this Maya?", "Is this yours to do?" |
| **Reviews** | Weekly review, time report, drafts awaiting approval |
| **Brain map** | People, threads and facts as a graph |
| **History** | Every conversation, searchable by meaning |
| **Connect AI tools** | One key per MCP client (Claude Code, Cursor, Claude Desktop), revocable at any time |

## 2. MCP: use AIOS from any AI tool

`ear-mcp` exposes 19 tools on the tailnet, including `get_daily_summary`, `list_conversations`, `search`, `ask`,
`get_commitments`, `set_commitment_done`, `get_people`, `get_facts`, `add_fact`, `get_threads`, `get_timeline`,
`get_goals`, `get_insights`, `get_time_breakdown` and `get_calendar`. Keys can be scoped to `agent` (read-only,
nothing personal). Writes can be switched off entirely in `ear.yaml`.

```bash
claude mcp add --transport http aios-ear https://<your-mac>.<tailnet>.ts.net/ear-mcp/mcp \
  --header "Authorization: Bearer <key from Connect AI tools>"
```

## 3. The terminal

```bash
ear-admin status                  # the numbers the Status page shows
ear-admin pair phone              # new phone token + QR (revokes the old one)
ear-admin failed                  # chunks held back by the quality gate
ear-admin retry <id> --lang en    # re-transcribe with a forced language
ear-admin enroll clean-voice.m4a  # enrol your voice (3 to 5 minutes of clean speech)
ear-hourly --force --dry-run      # preview the next hourly digest
ear-soak report --days 7          # reliability and silent-failure report

npm run agent -- list                                   # agents
npm run agent -- run chief-of-staff "Plan my week"      # talk to one
node scheduler/scheduler.js                             # fire due jobs now
node scheduler/watchdog.js --verbose                    # check and repair the stack
```

## Telegram

The hourly digest, the daily debrief at night, the morning brief and every alert arrive in one Telegram chat. Create
a bot with @BotFather and put `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_CHAT` in the env file named in `ear.yaml`.
