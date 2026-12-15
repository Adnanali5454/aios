/**
 * Ollama provider adapter — Ollama's /api/chat, on this Mac by default.
 *
 * Request shape: { model, messages, tools?, stream, think, keep_alive, options? }
 * Non-streaming response: a single JSON object with `message`, `done:true`,
 * and `prompt_eval_count` / `eval_count`.
 * Streaming response: newline-delimited JSON, one chunk per delta, final
 * chunk has done:true.
 *
 * Cost is always 0 for local. Any error here propagates so the orchestrator
 * (lib/ai/llm.ts) can decide whether to fall back to Anthropic.
 */
import {
  anthropicToolsToOllama,
  messagesToOllama,
  ollamaResponseToContent,
  type OllamaMessage,
} from "./tool-format"
import type {
  LLMCallOptions,
  LLMResponse,
  LLMStreamEvent,
  RoutingDecision,
  StopReason,
} from "../llm-types"

interface OllamaResponseChunk {
  message?: OllamaMessage
  done: boolean
  done_reason?: string
  prompt_eval_count?: number
  eval_count?: number
}

/**
 * Until the first byte. Covers loading a model that isn't in memory yet
 * (~30s for the 24 GB Qwen on this Mac) plus reading a long prompt.
 */
const FIRST_BYTE_TIMEOUT_MS = 120_000
/** A stream that goes quiet this long mid-answer has stalled. */
const STREAM_IDLE_TIMEOUT_MS = 60_000
/** Keep the model loaded between calls; Ollama's default (5m) means a cold load most times. */
const KEEP_ALIVE = "30m"

/**
 * Where Ollama is. The site runs on the same Mac as Ollama since the move
 * off Vercel, so the default is Ollama itself, not a bridge: the
 * ollama-mcp-bridge on :8000 belongs to AIOS and adds its own MCP tools
 * (filesystem, GitHub…) to every chat, which site features must not get.
 */
export function ollamaBaseUrl(): string {
  return (process.env.OLLAMA_BRIDGE_URL || process.env.OLLAMA_URL || "http://127.0.0.1:11434").replace(/\/+$/, "")
}

/**
 * The request body for both call styles. `think: false`: Qwen 3.x reasons
 * out loud by default, which spends the token budget before any answer
 * (a 20-token reply came back empty) and makes every call slower.
 * Callers want the answer.
 */
export function ollamaRequestBody(opts: LLMCallOptions, routing: RoutingDecision, stream: boolean) {
  return {
    model: routing.model,
    messages: messagesToOllama(opts.messages, opts.system),
    tools: anthropicToolsToOllama(opts.tools),
    stream,
    think: false,
    keep_alive: KEEP_ALIVE,
    options: {
      temperature: opts.temperature,
      num_predict: opts.maxTokens,
    },
  }
}

function mapDoneReason(raw: string | undefined, hadToolCalls: boolean): StopReason {
  if (hadToolCalls) return "tool_use"
  if (raw === "length") return "max_tokens"
  if (raw === "stop") return "end_turn"
  return "end_turn"
}

export async function ollamaCall(
  opts: LLMCallOptions,
  routing: RoutingDecision
): Promise<LLMResponse> {
  const started = Date.now()
  const res = await fetch(`${ollamaBaseUrl()}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(ollamaRequestBody(opts, routing, false)),
    signal: AbortSignal.timeout(FIRST_BYTE_TIMEOUT_MS),
  })

  if (!res.ok) {
    const errText = await res.text().catch(() => "")
    throw new Error(`Ollama HTTP ${res.status}: ${errText.slice(0, 200)}`)
  }

  const data = (await res.json()) as OllamaResponseChunk
  if (!data.message) {
    throw new Error("Ollama returned no message")
  }

  const { content, toolUses } = ollamaResponseToContent(data.message)
  const text = data.message.content ?? ""
  const promptTokens = data.prompt_eval_count ?? 0
  const completionTokens = data.eval_count ?? 0

  return {
    content,
    toolUses,
    stopReason: mapDoneReason(data.done_reason, toolUses.length > 0),
    text,
    routing: { provider: "ollama-local", model: routing.model, reason: routing.reason },
    usage: {
      promptTokens,
      completionTokens,
      costUsd: 0,
      latencyMs: Date.now() - started,
    },
    llmCallLogId: null,
  }
}

export async function* ollamaStream(
  opts: LLMCallOptions,
  routing: RoutingDecision
): AsyncGenerator<LLMStreamEvent> {
  const started = Date.now()
  // One controller, two deadlines: the first byte (model load + prompt), then
  // an idle limit between chunks. A total timeout would cut long answers off.
  const ctrl = new AbortController()
  let timer = setTimeout(() => ctrl.abort(new Error("Ollama took too long to start answering")), FIRST_BYTE_TIMEOUT_MS)
  const stillAlive = () => {
    clearTimeout(timer)
    timer = setTimeout(() => ctrl.abort(new Error("Ollama stopped mid-answer")), STREAM_IDLE_TIMEOUT_MS)
  }

  let res: Response
  try {
    res = await fetch(`${ollamaBaseUrl()}/api/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ollamaRequestBody(opts, routing, true)),
      signal: ctrl.signal,
    })
  } catch (err) {
    clearTimeout(timer)
    yield { type: "error", message: err instanceof Error ? err.message : String(err) }
    return
  }

  if (!res.ok || !res.body) {
    clearTimeout(timer)
    const errText = await res.text().catch(() => "")
    yield {
      type: "error",
      message: `Ollama HTTP ${res.status}: ${errText.slice(0, 200)}`,
    }
    return
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  let accumulatedText = ""
  let finalChunk: OllamaResponseChunk | null = null

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      stillAlive()
      buffer += decoder.decode(value, { stream: true })
      let nl: number
      while ((nl = buffer.indexOf("\n")) !== -1) {
        const line = buffer.slice(0, nl).trim()
        buffer = buffer.slice(nl + 1)
        if (!line) continue
        let chunk: OllamaResponseChunk
        try {
          chunk = JSON.parse(line) as OllamaResponseChunk
        } catch {
          continue
        }
        if (chunk.message?.content) {
          accumulatedText += chunk.message.content
          yield { type: "text_delta", text: chunk.message.content }
        }
        if (chunk.done) finalChunk = chunk
      }
    }
  } catch (err) {
    yield { type: "error", message: err instanceof Error ? err.message : String(err) }
    return
  } finally {
    clearTimeout(timer)
  }

  const finalMessage: OllamaMessage =
    finalChunk?.message ?? { role: "assistant", content: accumulatedText }
  if (finalChunk?.message) {
    finalMessage.content = accumulatedText || finalChunk.message.content
  }

  const { toolUses } = ollamaResponseToContent(finalMessage)
  for (const tu of toolUses) {
    yield { type: "tool_use_complete", id: tu.id, name: tu.name, input: tu.input }
  }

  yield {
    type: "stop",
    stopReason: mapDoneReason(finalChunk?.done_reason, toolUses.length > 0),
    usage: {
      promptTokens: finalChunk?.prompt_eval_count ?? 0,
      completionTokens: finalChunk?.eval_count ?? 0,
      costUsd: 0,
      latencyMs: Date.now() - started,
    },
    toolUses,
    text: accumulatedText,
  }
}

export interface BridgeHealth {
  online: boolean
  latencyMs: number | null
  toolCount: number | null
  modelCount: number | null
  bridgeUrl: string
  error?: string
}

// Stage-3 decision 9A — cache bridge health for 10s so the dashboard's
// 3-5s polling doesn't pummel the Ollama host. First request in a window
// pings; subsequent reads get the cached snapshot.
const BRIDGE_HEALTH_TTL_MS = 10_000
let _cachedHealth: { value: BridgeHealth; expiresAt: number } | null = null
let _inflightHealth: Promise<BridgeHealth> | null = null

async function _doBridgeHealthCheck(): Promise<BridgeHealth> {
  const url = ollamaBaseUrl()
  const started = Date.now()
  try {
    const [healthRes, tagsRes] = await Promise.all([
      fetch(`${url}/health`, { signal: AbortSignal.timeout(5000) }).catch(() => null),
      fetch(`${url}/api/tags`, { signal: AbortSignal.timeout(5000) }).catch(() => null),
    ])
    const latencyMs = Date.now() - started
    // Ollama itself has no /health; answering /api/tags is what "up" means.
    const online = !!tagsRes?.ok
    let toolCount: number | null = null
    let modelCount: number | null = null
    if (healthRes?.ok) {
      try {
        const health = (await healthRes.json()) as { tool_count?: number; tools?: number }
        toolCount = health.tool_count ?? health.tools ?? null
      } catch {
        /* health may not be JSON; ignore */
      }
    }
    if (tagsRes?.ok) {
      try {
        const tags = (await tagsRes.json()) as { models?: unknown[] }
        modelCount = Array.isArray(tags.models) ? tags.models.length : null
      } catch {
        /* ignore */
      }
    }
    return { online, latencyMs, toolCount, modelCount, bridgeUrl: url }
  } catch (err) {
    return {
      online: false,
      latencyMs: null,
      toolCount: null,
      modelCount: null,
      bridgeUrl: url,
      error: err instanceof Error ? err.message : String(err),
    }
  }
}

/**
 * Cached bridge health probe. Use this from polling endpoints to avoid
 * hammering the Ollama host. Manual refresh endpoints (e.g. the LLM
 * settings page's "Refresh" button) should call _doBridgeHealthCheck
 * directly or pass force=true.
 */
export async function checkBridgeHealth(opts: { force?: boolean } = {}): Promise<BridgeHealth> {
  if (!opts.force && _cachedHealth && _cachedHealth.expiresAt > Date.now()) {
    return _cachedHealth.value
  }
  if (_inflightHealth) return _inflightHealth
  _inflightHealth = _doBridgeHealthCheck()
    .then((value) => {
      _cachedHealth = { value, expiresAt: Date.now() + BRIDGE_HEALTH_TTL_MS }
      return value
    })
    .finally(() => {
      _inflightHealth = null
    })
  return _inflightHealth
}
