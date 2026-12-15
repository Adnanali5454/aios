/**
 * Public LLM abstraction surface.
 *
 *   callLLM(opts)    — single-shot non-streaming call. Use this unless you
 *                      need tokens as they arrive.
 *   streamLLM(opts)  — async iterator of LLMStreamEvent for one model turn.
 *                      Caller drives any agentic tool loop.
 *
 * Routing rules:
 *   1. forceProvider on the call wins.
 *   2. LLM_DEFAULT_MODE settings/env can pin everything to one provider.
 *   3. RouterStore rules override DEFAULT_ROUTING per task_profile.
 *   4. Local-routed calls fall back to Anthropic on bridge error when
 *      LLM_FALLBACK_TO_CLOUD is not "false" and forceProvider isn't
 *      ollama-local.
 *
 * Every call is written to the RouterStore call log. The write returns the
 * row id so a control panel can link agent steps to the exact LLM call.
 * Log write is awaited but errors are swallowed — telemetry never blocks
 * the user response.
 */
import {
  fallbackToCloudEnabled,
  getFallbackDecision,
  getRoutingDecision,
} from "./llm-routing"
import { logLLMCall, type LLMLogRow } from "./llm-log"
import { anthropicCall, anthropicStream } from "./providers/anthropic"
import { ollamaCall, ollamaStream } from "./providers/ollama-local"
import type {
  LLMCallOptions,
  LLMResponse,
  LLMStreamEvent,
  RoutingDecision,
} from "./llm-types"

export * from "./llm-types"
export { DEFAULT_ROUTING, invalidateRoutingCache } from "./llm-routing"

async function callOnce(opts: LLMCallOptions, routing: RoutingDecision): Promise<LLMResponse> {
  return routing.provider === "ollama-local"
    ? ollamaCall(opts, routing)
    : anthropicCall(opts, routing)
}

function baseLogRow(opts: LLMCallOptions): Pick<LLMLogRow, "callerId" | "taskProfile" | "sessionId" | "taskId" | "agentSlug"> {
  return {
    callerId: opts.callerId,
    taskProfile: opts.task,
    sessionId: opts.sessionId ?? null,
    taskId: opts.taskId ?? null,
    agentSlug: opts.agentSlug ?? null,
  }
}

/**
 * Single-shot call. Handles routing, fallback to Anthropic when the local
 * bridge errors (unless caller explicitly pinned to local), and telemetry.
 */
export async function callLLM(opts: LLMCallOptions): Promise<LLMResponse> {
  const routing = await getRoutingDecision(opts)

  if (routing.reason === "dry_run") {
    const logId = await logLLMCall({
      ...baseLogRow(opts),
      provider: routing.provider,
      model: routing.model,
      promptTokens: 0,
      completionTokens: 0,
      costUsd: 0,
      latencyMs: 0,
      toolCallsCount: 0,
      stopReason: "end_turn",
      error: null,
      forcedOverride: true,
      fallbackUsed: false,
      routingReason: "dry_run",
    })
    return {
      content: [{ type: "text", text: "[dry-run] no call made" }],
      toolUses: [],
      stopReason: "end_turn",
      text: "[dry-run] no call made",
      routing: { provider: routing.provider, model: routing.model, reason: "dry_run" },
      usage: { promptTokens: 0, completionTokens: 0, costUsd: 0, latencyMs: 0 },
      llmCallLogId: logId,
    }
  }

  try {
    const response = await callOnce(opts, routing)
    const logId = await logLLMCall({
      ...baseLogRow(opts),
      provider: response.routing.provider,
      model: response.routing.model,
      promptTokens: response.usage.promptTokens,
      completionTokens: response.usage.completionTokens,
      costUsd: response.usage.costUsd,
      latencyMs: response.usage.latencyMs,
      toolCallsCount: response.toolUses.length,
      stopReason: response.stopReason,
      error: null,
      forcedOverride: routing.forcedOverride,
      fallbackUsed: routing.fallbackUsed,
      routingReason: response.routing.reason,
    })
    return { ...response, llmCallLogId: logId }
  } catch (err) {
    const errMsg = err instanceof Error ? err.message : String(err)
    const canFallback =
      routing.provider === "ollama-local" &&
      fallbackToCloudEnabled() &&
      opts.forceProvider !== "ollama-local"

    if (!canFallback) {
      await logLLMCall({
        ...baseLogRow(opts),
        provider: routing.provider,
        model: routing.model,
        promptTokens: 0,
        completionTokens: 0,
        costUsd: 0,
        latencyMs: 0,
        toolCallsCount: 0,
        stopReason: "error",
        error: errMsg,
        forcedOverride: routing.forcedOverride,
        fallbackUsed: false,
        routingReason: routing.reason,
      })
      throw err
    }

    console.warn(`[llm] bridge error, falling back to Anthropic: ${errMsg}`)
    const fallback = await getFallbackDecision(opts)
    try {
      const response = await callOnce(opts, fallback)
      const logId = await logLLMCall({
        ...baseLogRow(opts),
        provider: response.routing.provider,
        model: response.routing.model,
        promptTokens: response.usage.promptTokens,
        completionTokens: response.usage.completionTokens,
        costUsd: response.usage.costUsd,
        latencyMs: response.usage.latencyMs,
        toolCallsCount: response.toolUses.length,
        stopReason: response.stopReason,
        error: `bridge_fallback: ${errMsg}`,
        forcedOverride: false,
        fallbackUsed: true,
        routingReason: "fallback_bridge_error",
      })
      return {
        ...response,
        routing: { ...response.routing, reason: "fallback_bridge_error" },
        llmCallLogId: logId,
      }
    } catch (err2) {
      const err2Msg = err2 instanceof Error ? err2.message : String(err2)
      await logLLMCall({
        ...baseLogRow(opts),
        provider: fallback.provider,
        model: fallback.model,
        promptTokens: 0,
        completionTokens: 0,
        costUsd: 0,
        latencyMs: 0,
        toolCallsCount: 0,
        stopReason: "error",
        error: `bridge_then_cloud: ${errMsg} | ${err2Msg}`,
        forcedOverride: false,
        fallbackUsed: true,
        routingReason: "fallback_bridge_error",
      })
      throw err2
    }
  }
}

/**
 * Streaming call. One model turn — caller iterates events and drives any
 * agentic tool loop in its own code (see lib/ai/llm-types LLMStreamEvent).
 *
 * Fallback for streams is not transparent: errors propagate as 'error'
 * events. Single-shot callLLM is the right tool when transparent fallback
 * matters.
 *
 * Log row id is exposed via the final 'stop' event (event.llmCallLogId)
 * so an agent runner can link its steps to the call.
 */
export async function* streamLLM(opts: LLMCallOptions): AsyncGenerator<LLMStreamEvent> {
  const routing = await getRoutingDecision(opts)

  if (routing.reason === "dry_run") {
    yield { type: "text_delta", text: "[dry-run] no call made" }
    const dryLogId = await logLLMCall({
      ...baseLogRow(opts),
      provider: routing.provider,
      model: routing.model,
      promptTokens: 0,
      completionTokens: 0,
      costUsd: 0,
      latencyMs: 0,
      toolCallsCount: 0,
      stopReason: "end_turn",
      error: null,
      forcedOverride: true,
      fallbackUsed: false,
      routingReason: "dry_run",
    })
    yield {
      type: "stop",
      stopReason: "end_turn",
      usage: { promptTokens: 0, completionTokens: 0, costUsd: 0, latencyMs: 0 },
      toolUses: [],
      text: "[dry-run] no call made",
      llmCallLogId: dryLogId,
    }
    return
  }

  const stream =
    routing.provider === "ollama-local"
      ? ollamaStream(opts, routing)
      : anthropicStream(opts, routing)

  let logged = false
  for await (const ev of stream) {
    if (ev.type === "stop") {
      const logId = await logLLMCall({
        ...baseLogRow(opts),
        provider: routing.provider,
        model: routing.model,
        promptTokens: ev.usage.promptTokens,
        completionTokens: ev.usage.completionTokens,
        costUsd: ev.usage.costUsd,
        latencyMs: ev.usage.latencyMs,
        toolCallsCount: ev.toolUses.length,
        stopReason: ev.stopReason,
        error: null,
        forcedOverride: routing.forcedOverride,
        fallbackUsed: routing.fallbackUsed,
        routingReason: routing.reason,
      })
      logged = true
      yield { ...ev, llmCallLogId: logId }
      continue
    } else if (ev.type === "error" && !logged) {
      await logLLMCall({
        ...baseLogRow(opts),
        provider: routing.provider,
        model: routing.model,
        promptTokens: 0,
        completionTokens: 0,
        costUsd: 0,
        latencyMs: 0,
        toolCallsCount: 0,
        stopReason: "error",
        error: ev.message,
        forcedOverride: routing.forcedOverride,
        fallbackUsed: routing.fallbackUsed,
        routingReason: routing.reason,
      })
      logged = true
    }
    yield ev
  }
}
