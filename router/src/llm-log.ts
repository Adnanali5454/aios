/**
 * Fire-and-forget writer for the call log (through the RouterStore).
 *
 * Never throws and never delays the caller's response. Logging is best-effort telemetry.
 */
import { getRouterStore } from "./store"
import type { Provider, RoutingReason, StopReason } from "./llm-types"

export interface LLMLogRow {
  callerId: string
  taskProfile: string
  provider: Provider
  model: string
  promptTokens: number
  completionTokens: number
  costUsd: number
  latencyMs: number
  toolCallsCount: number
  stopReason: StopReason | null
  error: string | null
  forcedOverride: boolean
  fallbackUsed: boolean
  routingReason: RoutingReason
  sessionId: string | null
  taskId: number | null
  agentSlug: string | null
}

/**
 * Fire-and-forget log row insert. Returns a promise that resolves to the
 * inserted row id (or null on failure) so callers that need the id for
 * an FK can await it; callers that don't care can ignore.
 */
export function logLLMCall(row: LLMLogRow): Promise<number | null> {
  return getRouterStore()
    .logCall(row)
    .catch((err: unknown) => {
      console.error("[llm-log] write failed:", err instanceof Error ? err.message : err)
      return null
    })
}
