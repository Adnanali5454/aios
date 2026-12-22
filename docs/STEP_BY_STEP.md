# Set up AIOS, step by step

AIOS is AI agents that run on your own Mac. It is free and open source. This guide is for people who have not done this before.

You need an Apple Silicon Mac with macOS 14 or newer. 32 GB of memory or more is recommended for the bigger models. The small one in this guide runs on less.

## 1. Install the tools

1. Install [Node.js](https://nodejs.org) 22 or newer.
2. Install [Ollama](https://ollama.com/download) and open it once. It runs AI models on your Mac.

## 2. Download AIOS

```bash
git clone https://github.com/Adnanali5454/aios.git
cd aios
```

## 3. Install and check

```bash
npm install
npm test
```

## 4. Download two small local models

```bash
ollama pull qwen2.5:3b
ollama pull qwen3-embedding:0.6b
```

## 5. Talk to an agent

```bash
npm run agent -- list
npm run agent -- run chief-of-staff "Plan my week. I need to call the bank, finish the report and book a dentist."
```

If the local model cannot do a task, AIOS can use Claude as a backup. That is optional. To allow it, run this first with your own key:

```bash
export ANTHROPIC_API_KEY=your-key
```

## 6. Make your own agent

1. Open the folder `agents/definitions`. Each agent is one folder of text files.
2. Copy `chief-of-staff` and give the copy a new name.
3. Change `identity.md` (who it is) and `behavior.md` (how it works).
4. Change the name in `config.json`.
5. Run `npm run agent -- list` and check that yours is there.

## 7. Next steps

- Bigger local models: [LOCAL_LLMS.md](LOCAL_LLMS.md)
- Jobs that run on a schedule: see the scheduler section in the [README](../README.md)
- How it all fits together: [ARCHITECTURE.md](ARCHITECTURE.md)

## If something goes wrong

| What you see | What to do |
|---|---|
| `connection refused` on port 11434 | Ollama is not running. Open the Ollama app. |
| Answers are very slow | The model is too big for your memory. Stay with `qwen2.5:3b`. |

## Good to know

- Built and tested on Macs only.
- There is no one-click installer yet.
- The Ear part records audio. Only record people who know and agree.

The install, the tests and the agent list were run on a clean copy on 22 December 2026.

## Stuck?

- Open an [issue](https://github.com/Adnanali5454/aios/issues) and say which step you were on.
- Want it set up for you? Visit [landingease.com](https://landingease.com).
