/**
 * Anthropic provider adapter.
 *
 * Wraps the @anthropic-ai/sdk client. Single-shot via messages.create();
 * streaming via messages.stream() which returns typed events and handles
 * partial-JSON reassembly for tool_use input deltas.
 *
 * Cost is computed from response usage tokens against lib/ai/llm-pricing.
 */
import Anthropic from "@anthropic-ai/sdk"
import { calculateCost } from "../llm-pricing"
import type {
  LLMCallOptions,
  LLMContentBlock,
  LLMResponse,
  LLMStreamEvent,
  LLMToolUse,
  RoutingDecision,
  StopReason,
} from "../llm-types"

let _client: Anthropic | null = null
function client(): Anthropic {
  if (!_client) {
    if (!process.env.ANTHROPIC_API_KEY) {
      throw new Error("ANTHROPIC_API_KEY is not configured")
    }
    _client = new Anthropic({ apiKey: process.env.ANTHROPIC_API_KEY })
  }
  return _client
}

/** Models up to 4.6 take a temperature and think only when asked. Later ones reject sampling settings and always think. */
function isOlderModel(model: string): boolean {
  return /^claude-(3|(opus|sonnet|haiku)-4-[0-6](-|$)|(opus|sonnet)-4-\d{8})/.test(model)
}

/** Thinking counts toward max_tokens, so a caller's limit for the answer gets room for it on top. */
const THINKING_ROOM = 8_000

function limits(opts: LLMCallOptions, model: string): { max_tokens: number; temperature?: number } {
  const answer = opts.maxTokens ?? 4096
  return isOlderModel(model) ? { max_tokens: answer, temperature: opts.temperature } : { max_tokens: answer + THINKING_ROOM }
}

const REFUSED = "Claude declined this request (safety check), so there is no answer."

/** The blocks to send back on the next turn: text, tool calls, and thinking exactly as it came (even when it looks empty). */
function toContent(blocks: Anthropic.ContentBlock[]): LLMContentBlock[] {
  const out: LLMContentBlock[] = []
  for (const b of blocks) {
    if (b.type === "text") out.push({ type: "text", text: b.text })
    else if (b.type === "tool_use") out.push({ type: "tool_use", id: b.id, name: b.name, input: b.input as Record<string, unknown> })
    else if (b.type === "thinking") out.push({ type: "thinking", thinking: b.thinking, signature: b.signature })
    else if (b.type === "redacted_thinking") out.push({ type: "redacted_thinking", data: b.data })
  }
  return out
}

function mapStopReason(raw: string | null | undefined): StopReason {
  switch (raw) {
    case "end_turn":
      return "end_turn"
    case "tool_use":
      return "tool_use"
    case "max_tokens":
      return "max_tokens"
    case "stop_sequence":
      return "stop_sequence"
    case "refusal":
      return "refusal"
    default:
      return "end_turn"
  }
}

/**
 * Convert our LLMMessage[] to Anthropic.MessageParam[]. The shapes are
 * already aligned — this is mostly a typecast — but we strip "system"
 * roles from the messages array (Anthropic takes system as a top-level
 * field, not as a message).
 */
function toAnthropicMessages(opts: LLMCallOptions): Anthropic.MessageParam[] {
  return opts.messages
    .filter((m) => m.role !== "system")
    .map((m) => ({
      role: m.role as "user" | "assistant",
      content: m.content as unknown as Anthropic.MessageParam["content"],
    }))
}

function toAnthropicTools(opts: LLMCallOptions): Anthropic.Tool[] | undefined {
  if (!opts.tools || opts.tools.length === 0) return undefined
  return opts.tools.map((t) => ({
    name: t.name,
    description: t.description,
    input_schema: t.input_schema as Anthropic.Tool["input_schema"],
  }))
}

export async function anthropicCall(
  opts: LLMCallOptions,
  routing: RoutingDecision
): Promise<LLMResponse> {
  const started = Date.now()
  const response = await client().messages.create({
    model: routing.model,
    ...limits(opts, routing.model),
    system: opts.system,
    messages: toAnthropicMessages(opts),
    tools: toAnthropicTools(opts),
  })

  const content = toContent(response.content)

  const toolUses: LLMToolUse[] = response.content
    .filter((b): b is Anthropic.ToolUseBlock => b.type === "tool_use")
    .map((b) => ({ id: b.id, name: b.name, input: b.input as Record<string, unknown> }))

  const stopReason = mapStopReason(response.stop_reason)
  const answer = content
    .filter((b): b is { type: "text"; text: string } => b.type === "text")
    .map((b) => b.text)
    .join("")
  const text = answer || (stopReason === "refusal" ? REFUSED : "")

  const promptTokens = response.usage.input_tokens
  const completionTokens = response.usage.output_tokens
  const costUsd = calculateCost("anthropic", routing.model, promptTokens, completionTokens)
  const latencyMs = Date.now() - started

  return {
    content,
    toolUses,
    stopReason,
    text,
    routing: { provider: "anthropic", model: routing.model, reason: routing.reason },
    usage: { promptTokens, completionTokens, costUsd, latencyMs },
    llmCallLogId: null,
  }
}

export async function* anthropicStream(
  opts: LLMCallOptions,
  routing: RoutingDecision
): AsyncGenerator<LLMStreamEvent> {
  const started = Date.now()
  const stream = client().messages.stream({
    model: routing.model,
    ...limits(opts, routing.model),
    system: opts.system,
    messages: toAnthropicMessages(opts),
    tools: toAnthropicTools(opts),
  })

  try {
    for await (const event of stream) {
      if (event.type === "content_block_start" && event.content_block.type === "tool_use") {
        yield {
          type: "tool_use_start",
          id: event.content_block.id,
          name: event.content_block.name,
        }
      } else if (
        event.type === "content_block_delta" &&
        event.delta.type === "text_delta"
      ) {
        yield { type: "text_delta", text: event.delta.text }
      }
    }

    const final = await stream.finalMessage()
    const toolUses: LLMToolUse[] = final.content
      .filter((b): b is Anthropic.ToolUseBlock => b.type === "tool_use")
      .map((b) => ({ id: b.id, name: b.name, input: b.input as Record<string, unknown> }))

    for (const tu of toolUses) {
      yield { type: "tool_use_complete", id: tu.id, name: tu.name, input: tu.input }
    }

    const stopReason = mapStopReason(final.stop_reason)
    let text = final.content
      .filter((b): b is Anthropic.TextBlock => b.type === "text")
      .map((b) => b.text)
      .join("")
    if (!text && stopReason === "refusal") {
      text = REFUSED
      yield { type: "text_delta", text }
    }

    const promptTokens = final.usage.input_tokens
    const completionTokens = final.usage.output_tokens
    const costUsd = calculateCost("anthropic", routing.model, promptTokens, completionTokens)

    yield {
      type: "stop",
      stopReason,
      usage: {
        promptTokens,
        completionTokens,
        costUsd,
        latencyMs: Date.now() - started,
      },
      toolUses,
      text,
      content: toContent(final.content),
    }
  } catch (err) {
    yield { type: "error", message: err instanceof Error ? err.message : String(err) }
  }
}
