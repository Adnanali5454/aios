# Local models: what runs where, and why

Everything below runs on one Apple Silicon Mac. A machine with 64 GB or more of unified memory is comfortable;
32 GB works with the smaller models.

## Text models (Ollama)

| Job | Default model | Why |
|---|---|---|
| Chat with tools, long-form, reasoning | `qwen3.6:35b-a3b` (32k context variant) | Mixture-of-experts: large-model quality with a small active parameter count, so it is fast on a Mac |
| Fast extraction (classify, label, JSON) | `qwen2.5:3b` | Tiny and instant for high-volume structured output |
| Embeddings (search by meaning) | `qwen3-embedding:0.6b` | Multilingual (English, Hindi, Hinglish), small enough to re-embed everything in the background |
| Computer use | `claude-sonnet-5-6` (cloud) | Needs vision and long tool chains |

Install and pull:

```bash
brew install ollama
ollama serve &                     # or run the Ollama app
ollama pull qwen2.5:3b
ollama pull qwen3-embedding:0.6b
ollama pull <your-main-model>      # then set it in router DEFAULT_ROUTING or a routing rule
```

**Context window.** Create a 32k-context variant with a Modelfile (`FROM <model>` + `PARAMETER num_ctx 32768`) and
`ollama create <name>-32k -f Modelfile`. Long digests need it.

**Thinking off for product calls.** The router sends `think: false`. Reasoning-by-default models otherwise spend the
token budget thinking out loud and come back empty or slow.

**Keep alive.** Requests set a keep-alive so the main model stays loaded between calls; the first call after a
cold start can take about 30 seconds while the weights load.

**Heavy-model etiquette.** `ear.yaml → scheduling.heavy_model_markers` lists model names (for example `70b`). When one
of those is loaded, background capture work waits (up to `ambient_max_defer_minutes`) instead of fighting it for memory.

## Routing (router/)

```ts
import { callLLM } from "@aios/router"

const r = await callLLM({
  task: "fast-extraction",              // picks the model from DEFAULT_ROUTING or a stored rule
  callerId: "inbox-triage",             // shows up in the call log
  messages: [{ role: "user", content: "Classify: ..." }],
})
console.log(r.text, r.routing, r.usage)  // usage.costUsd is 0 for local calls
```

| Mode (`LLM_DEFAULT_MODE` or the store) | Effect |
|---|---|
| `normal` | Rule or default per task; local errors fall back to Claude when `LLM_FALLBACK_TO_CLOUD` is not `false` |
| `force-local` | Everything on Ollama (offline, or zero-cost days) |
| `force-cloud` | Everything on Claude (the Mac is busy or down) |
| `dry-run` | No model is called; a log row is written. For testing pipelines |

Fallback always goes to a Claude model: a rule whose fallback names a local model is replaced with the default,
so an Ollama outage never turns into a 404 from the cloud.

## Speech (ear/)

| Stage | Model | Notes |
|---|---|---|
| Voice activity | Silero VAD v5 | On the phone (skip silence before upload) and again in whisper.cpp |
| Transcription | whisper.cpp with a large-v3 fine-tune for Hinglish in Roman script | `language: en` because that fine-tune was trained that way; set your own model in `ear.yaml` |
| Re-run on low quality | whisper.cpp large-v3 with beam search 5 | Only when the quality gate fails |
| Speaker ID, phone and calls | WeSpeaker ResNet34 (sherpa-onnx) | Owner match threshold 0.80; naming anyone else needs 0.92 and a margin |
| Speaker ID, meetings | 3D-Speaker CAM++ (sherpa-onnx) | Better separation on video-call audio; never compared with the phone model's vectors |

Measured lesson: one transcription lane is faster than two on a single GPU (two Whisper processes contend for it).
Speed comes from overlapping diarization (CPU) with transcription (GPU) inside one chunk.

## The quality gate

A transcript is accepted only if: average log-probability ≥ -1.1, compression ratio ≤ 2.4, repeated 4-grams ≤ 35%,
no segment repeated more than 3 times, 25 to 260 words per minute, duration within 3 s of the audio, and no
stock hallucination phrase ("thanks for watching", "please subscribe", ...). Failures go to quarantine for a
re-run or your decision, and are never silently dropped.
