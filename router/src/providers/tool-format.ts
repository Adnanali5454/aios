/**
 * Translates between Anthropic's tool/content shapes and Ollama's.
 *
 * Anthropic tool definition:
 *   { name, description, input_schema: { type: "object", properties: {...} } }
 * Ollama tool definition (OpenAI-compatible shape used by Ollama's /api/chat):
 *   { type: "function", function: { name, description, parameters: <same json schema> } }
 *
 * Anthropic assistant content with tool calls:
 *   [{ type: "text", text }, { type: "tool_use", id, name, input }]
 *   stop_reason: "tool_use"
 *
 * Ollama assistant message with tool calls:
 *   { role: "assistant", content: "...", tool_calls: [{ function: { name, arguments } }] }
 *
 * Anthropic tool result (sent back as a user message):
 *   { role: "user", content: [{ type: "tool_result", tool_use_id, content }] }
 *
 * Ollama tool result:
 *   { role: "tool", content: "...", tool_call_id? }
 */
import type {
  LLMContentBlock,
  LLMMessage,
  LLMTool,
  LLMToolUse,
} from "../llm-types"

export interface OllamaTool {
  type: "function"
  function: {
    name: string
    description?: string
    parameters: Record<string, unknown>
  }
}

export interface OllamaMessage {
  role: "system" | "user" | "assistant" | "tool"
  content: string
  tool_calls?: Array<{
    function: { name: string; arguments: Record<string, unknown> }
  }>
}

export function anthropicToolsToOllama(tools: LLMTool[] | undefined): OllamaTool[] | undefined {
  if (!tools || tools.length === 0) return undefined
  return tools.map((t) => ({
    type: "function" as const,
    function: {
      name: t.name,
      description: t.description,
      parameters: t.input_schema,
    },
  }))
}

/**
 * Convert our LLMMessage[] (Anthropic-shaped) into Ollama's message format.
 *
 * tool_use blocks emitted by a prior assistant turn collapse into the
 * assistant's tool_calls field. tool_result blocks become separate
 * role="tool" messages.
 */
export function messagesToOllama(
  messages: LLMMessage[],
  system?: string
): OllamaMessage[] {
  const out: OllamaMessage[] = []
  if (system) out.push({ role: "system", content: system })

  for (const m of messages) {
    if (typeof m.content === "string") {
      out.push({ role: m.role === "system" ? "system" : m.role, content: m.content })
      continue
    }

    if (m.role === "assistant") {
      const textParts: string[] = []
      const toolCalls: NonNullable<OllamaMessage["tool_calls"]> = []
      for (const block of m.content) {
        if (block.type === "text") textParts.push(block.text)
        else if (block.type === "tool_use") {
          toolCalls.push({
            function: { name: block.name, arguments: block.input },
          })
        }
      }
      const msg: OllamaMessage = { role: "assistant", content: textParts.join("\n") }
      if (toolCalls.length > 0) msg.tool_calls = toolCalls
      out.push(msg)
      continue
    }

    // user/system role with structured content — flatten text, expand tool_results.
    const userTexts: string[] = []
    for (const block of m.content) {
      if (block.type === "text") {
        userTexts.push(block.text)
      } else if (block.type === "tool_result") {
        // emit as a tool message
        out.push({ role: "tool", content: block.content })
      }
    }
    if (userTexts.length > 0) {
      out.push({ role: m.role === "system" ? "system" : "user", content: userTexts.join("\n") })
    }
  }

  return out
}

/**
 * Translate an Ollama assistant response (text + optional tool_calls) into
 * our Anthropic-shaped content block array.
 *
 * Synthetic IDs are generated for tool_use blocks because Ollama doesn't
 * supply call IDs. The caller pairs them with subsequent tool_result blocks
 * via the same id.
 */
export function ollamaResponseToContent(message: OllamaMessage): {
  content: LLMContentBlock[]
  toolUses: LLMToolUse[]
} {
  const content: LLMContentBlock[] = []
  const toolUses: LLMToolUse[] = []

  if (message.content && message.content.length > 0) {
    content.push({ type: "text", text: message.content })
  }

  if (message.tool_calls && message.tool_calls.length > 0) {
    for (let i = 0; i < message.tool_calls.length; i++) {
      const call = message.tool_calls[i]
      const id = `ollama_tool_${Date.now()}_${i}`
      const input = (call.function.arguments ?? {}) as Record<string, unknown>
      content.push({ type: "tool_use", id, name: call.function.name, input })
      toolUses.push({ id, name: call.function.name, input })
    }
  }

  return { content, toolUses }
}
