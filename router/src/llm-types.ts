/**
 * Public types for the LLM abstraction (src/llm.ts).
 *
 * Content blocks mirror the Anthropic SDK's shape on purpose, so code written
 * against Anthropic-style messages and tools works unchanged. The Ollama
 * adapter is the side that translates.
 */

export type Provider = "anthropic" | "ollama-local"

export type LLMTaskProfile =
  | "chat-with-tools"
  | "long-form-generation"
  | "fast-extraction"
  | "short-form-copy"
  | "reasoning"
  | "computer-use"

export type LLMDefaultMode = "normal" | "force-local" | "force-cloud" | "dry-run"

export type StopReason = "end_turn" | "tool_use" | "max_tokens" | "stop_sequence" | "refusal" | "error"

/** Discriminated content blocks — mirror Anthropic's shape. */
export type LLMTextBlock = { type: "text"; text: string }
export type LLMToolUseBlock = {
  type: "tool_use"
  id: string
  name: string
  input: Record<string, unknown>
}
export type LLMToolResultBlock = {
  type: "tool_result"
  tool_use_id: string
  content: string
  is_error?: boolean
}
/** Claude's reasoning blocks. Opaque: hand them back unchanged with the tool results; other providers skip them. */
export type LLMThinkingBlock =
  | { type: "thinking"; thinking: string; signature: string }
  | { type: "redacted_thinking"; data: string }
export type LLMContentBlock = LLMTextBlock | LLMToolUseBlock | LLMToolResultBlock | LLMThinkingBlock

export interface LLMMessage {
  role: "user" | "assistant" | "system"
  content: string | LLMContentBlock[]
}

/** Anthropic-shaped tool definition — input_schema is JSON schema. */
export interface LLMTool {
  name: string
  /** Optional to match Anthropic.Tool's `description?: string`. */
  description?: string
  input_schema: Record<string, unknown>
}

export interface LLMToolUse {
  id: string
  name: string
  input: Record<string, unknown>
}

export interface LLMUsage {
  promptTokens: number
  completionTokens: number
  costUsd: number
  latencyMs: number
}

export type RoutingReason =
  | "default"
  | "db_rule"
  | "force_provider"
  | "force_mode_local"
  | "force_mode_cloud"
  | "dry_run"
  | "fallback_bridge_error"

export interface RoutingDecision {
  provider: Provider
  model: string
  reason: RoutingReason
  forcedOverride: boolean
  fallbackUsed: boolean
}

export interface LLMCallOptions {
  task: LLMTaskProfile
  messages: LLMMessage[]
  tools?: LLMTool[]
  system?: string
  maxTokens?: number
  temperature?: number
  /** Admin override — caller demands a specific provider for this call. */
  forceProvider?: Provider
  forceModel?: string
  /** For logging + debugging. e.g. "chat", "daily-digest". */
  callerId: string
  /** Optional session id for trace-back (a chat thread, etc.). */
  sessionId?: string
  /** Agent-runner linkage — task this call belongs to, if any. */
  taskId?: number
  /** Agent-runner linkage — agent that issued this call, if any. */
  agentSlug?: string
}

export interface LLMResponse {
  content: LLMContentBlock[]
  toolUses: LLMToolUse[]
  stopReason: StopReason
  /** Text concatenation of any text blocks — convenience for non-tool callers. */
  text: string
  routing: {
    provider: Provider
    model: string
    reason: RoutingReason
  }
  usage: LLMUsage
  /** llm_call_log row id for FK from agent_task_steps. Null on log failure. */
  llmCallLogId: number | null
}

/** Streaming events emitted by streamLLM. One stream = one model turn. */
export type LLMStreamEvent =
  | { type: "text_delta"; text: string }
  | { type: "tool_use_start"; id: string; name: string }
  | { type: "tool_use_complete"; id: string; name: string; input: Record<string, unknown> }
  | {
      type: "stop"
      stopReason: StopReason
      usage: LLMUsage
      toolUses: LLMToolUse[]
      text: string
      /** The whole turn, when the provider returns blocks that must be sent back unchanged (Claude's thinking). */
      content?: LLMContentBlock[]
      /** llm_call_log row id for FK from agent_task_steps. Set by the orchestrator after the log write completes. */
      llmCallLogId?: number | null
    }
  | { type: "error"; message: string }
