/**
 * Shared agentic tool loop. Per Stage-1 decision 2A.
 *
 * Three call sites used to own this loop independently:
 *   - app/api/admin/ai/personal-chat/route.ts (non-streaming + fake client-stream)
 *   - app/api/chat/route.ts (true upstream streaming)
 *   - the agent runner (agents/ in this repo)
 *
 * They all do the same thing:
 *   1. Call the LLM with messages + tools
 *   2. For each tool_use in the response, execute the tool
 *   3. Append the assistant message + tool_results back to messages
 *   4. Repeat until the model stops asking for tools, or maxLoops or maxCostUsd is hit
 *
 * runAgentLoop encapsulates that. The caller passes:
 *   - executor: (name, input) => Promise<string>     — how to run a tool
 *   - onStep: optional observer for streaming UIs and step logging
 *   - mode: 'streaming' (yields LLMStreamEvents and waits) or 'collected'
 *           (one-shot, returns the final text + full step trace)
 *
 * The agent runner uses 'streaming' so the Run-task UI sees live
 * text. personal-chat keeps 'collected' to preserve its existing fake-stream
 * UX (no behavior change). /api/chat already streams — uses 'streaming'.
 */
import { callLLM, streamLLM, type LLMContentBlock, type LLMMessage, type LLMTaskProfile, type LLMTool, type StopReason } from "./llm"

export interface AgentLoopStep {
  /** 1-indexed. */
  stepNumber: number
  type: "llm_call" | "tool_call"
  /** For llm_call: the model's response text. For tool_call: '' (text in toolResult). */
  text: string
  toolName?: string
  toolInput?: Record<string, unknown>
  toolResult?: string
  toolUseId?: string
  llmCallLogId?: number | null
  stopReason?: StopReason
  durationMs: number
  error?: string
}

export interface RunAgentLoopOptions {
  task: LLMTaskProfile
  callerId: string
  agentSlug?: string
  taskId?: number
  sessionId?: string
  /** Multi-turn conversation context. Passed through to tool executors. */
  conversationId?: number
  /** Ties the agent loop to a confirmed computer-use session. */
  computerUseSessionId?: number
  system?: string
  messages: LLMMessage[]
  tools: LLMTool[] | undefined
  executor: (
    name: string,
    input: Record<string, unknown>,
    ctx: {
      sessionId?: string
      taskId?: number
      agentSlug?: string
      conversationId?: number
      computerUseSessionId?: number
    }
  ) => Promise<string>
  maxLoops?: number
  /** Stop before the next model call once this much was spent. Local calls cost nothing. */
  maxCostUsd?: number
  maxTokens?: number
  temperature?: number
  /** Called at every significant event. Errors thrown here propagate. */
  onStep?: (step: AgentLoopStep) => void | Promise<void>
  /** Called for every streaming text delta when mode='streaming'. */
  onTextDelta?: (text: string) => void | Promise<void>
  /** Called when a tool is about to execute (streaming UI status hint). */
  onToolStatus?: (toolName: string) => void | Promise<void>
  mode?: "streaming" | "collected"
}

export interface AgentLoopResult {
  text: string
  stopReason: StopReason | "max_loops" | "max_cost"
  steps: AgentLoopStep[]
  costUsd: number
  /** Total messages including the assistant turn(s) and tool_results appended. */
  messages: LLMMessage[]
}

const DEFAULT_MAX_LOOPS = 8

async function executeToolsAndAppend(
  messages: LLMMessage[],
  toolUses: Array<{ id: string; name: string; input: Record<string, unknown> }>,
  opts: RunAgentLoopOptions,
  steps: AgentLoopStep[]
): Promise<void> {
  const ctx = {
    sessionId: opts.sessionId,
    taskId: opts.taskId,
    agentSlug: opts.agentSlug,
    conversationId: opts.conversationId,
    computerUseSessionId: opts.computerUseSessionId,
  }
  const toolResults: Array<{ type: "tool_result"; tool_use_id: string; content: string; is_error?: boolean }> = []

  for (const tu of toolUses) {
    if (opts.onToolStatus) await opts.onToolStatus(tu.name)
    const startedAt = Date.now()
    let resultText: string
    let isError: boolean | undefined
    try {
      resultText = await opts.executor(tu.name, tu.input, ctx)
    } catch (err) {
      resultText = `[error] ${err instanceof Error ? err.message : String(err)}`
      isError = true
    }
    const step: AgentLoopStep = {
      stepNumber: steps.length + 1,
      type: "tool_call",
      text: "",
      toolName: tu.name,
      toolInput: tu.input,
      toolResult: resultText,
      toolUseId: tu.id,
      durationMs: Date.now() - startedAt,
      error: isError ? resultText : undefined,
    }
    steps.push(step)
    if (opts.onStep) await opts.onStep(step)

    toolResults.push({
      type: "tool_result",
      tool_use_id: tu.id,
      content: resultText,
      is_error: isError,
    })
  }

  if (toolResults.length > 0) {
    messages.push({ role: "user", content: toolResults })
  }
}

export async function runAgentLoop(opts: RunAgentLoopOptions): Promise<AgentLoopResult> {
  const messages: LLMMessage[] = [...opts.messages]
  const steps: AgentLoopStep[] = []
  const maxLoops = opts.maxLoops ?? DEFAULT_MAX_LOOPS
  const mode = opts.mode ?? "collected"

  let stopReason: StopReason | "max_loops" | "max_cost" = "end_turn"
  let finalText = ""
  let naturalExit = false
  let costUsd = 0

  for (let i = 0; i < maxLoops; i++) {
    if (opts.maxCostUsd !== undefined && costUsd >= opts.maxCostUsd) {
      return { text: finalText, stopReason: "max_cost", steps, costUsd, messages }
    }
    const startedAt = Date.now()

    if (mode === "streaming") {
      let textBuf = ""
      const toolUses: Array<{ id: string; name: string; input: Record<string, unknown> }> = []
      let lastStop: StopReason = "end_turn"
      let logId: number | null = null
      let whole: LLMContentBlock[] | undefined

      for await (const ev of streamLLM({
        task: opts.task,
        callerId: opts.callerId,
        agentSlug: opts.agentSlug,
        taskId: opts.taskId,
        sessionId: opts.sessionId,
        system: opts.system,
        messages,
        tools: opts.tools,
        maxTokens: opts.maxTokens,
        temperature: opts.temperature,
      })) {
        if (ev.type === "text_delta") {
          textBuf += ev.text
          if (opts.onTextDelta) await opts.onTextDelta(ev.text)
        } else if (ev.type === "tool_use_complete") {
          toolUses.push({ id: ev.id, name: ev.name, input: ev.input })
        } else if (ev.type === "stop") {
          lastStop = ev.stopReason
          logId = ev.llmCallLogId ?? null
          whole = ev.content
          costUsd += ev.usage.costUsd
        } else if (ev.type === "error") {
          stopReason = "error"
          const errStep: AgentLoopStep = {
            stepNumber: steps.length + 1,
            type: "llm_call",
            text: textBuf,
            llmCallLogId: null,
            stopReason: "error",
            durationMs: Date.now() - startedAt,
            error: ev.message,
          }
          steps.push(errStep)
          if (opts.onStep) await opts.onStep(errStep)
          return { text: textBuf, stopReason, steps, costUsd, messages }
        }
      }

      const llmStep: AgentLoopStep = {
        stepNumber: steps.length + 1,
        type: "llm_call",
        text: textBuf,
        llmCallLogId: logId,
        stopReason: lastStop,
        durationMs: Date.now() - startedAt,
      }
      steps.push(llmStep)
      if (opts.onStep) await opts.onStep(llmStep)
      finalText = textBuf

      const assistantContent: LLMContentBlock[] = []
      if (textBuf) assistantContent.push({ type: "text", text: textBuf })
      for (const tu of toolUses) {
        assistantContent.push({ type: "tool_use", id: tu.id, name: tu.name, input: tu.input })
      }
      messages.push({
        role: "assistant",
        content: whole ?? assistantContent,
      })

      if (toolUses.length === 0 || lastStop !== "tool_use") {
        stopReason = lastStop
        naturalExit = true
        break
      }
      await executeToolsAndAppend(messages, toolUses, opts, steps)
      continue
    }

    // collected mode — non-streaming callLLM
    const response = await callLLM({
      task: opts.task,
      callerId: opts.callerId,
      agentSlug: opts.agentSlug,
      taskId: opts.taskId,
      sessionId: opts.sessionId,
      system: opts.system,
      messages,
      tools: opts.tools,
      maxTokens: opts.maxTokens,
      temperature: opts.temperature,
    })
    costUsd += response.usage.costUsd
    const llmStep: AgentLoopStep = {
      stepNumber: steps.length + 1,
      type: "llm_call",
      text: response.text,
      llmCallLogId: response.llmCallLogId,
      stopReason: response.stopReason,
      durationMs: Date.now() - startedAt,
    }
    steps.push(llmStep)
    if (opts.onStep) await opts.onStep(llmStep)
    finalText = response.text

    messages.push({
      role: "assistant",
      content: response.content as unknown as LLMMessage["content"],
    })

    // Only a completed tool turn runs tools: at max_tokens or a refusal, the last call can be cut off.
    if (response.toolUses.length === 0 || response.stopReason !== "tool_use") {
      stopReason = response.stopReason
      naturalExit = true
      break
    }
    await executeToolsAndAppend(messages, response.toolUses, opts, steps)
  }

  if (!naturalExit && stopReason !== "error") {
    stopReason = "max_loops"
  }

  return { text: finalText, stopReason, steps, costUsd, messages }
}
