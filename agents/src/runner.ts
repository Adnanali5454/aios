/**
 * Runs one agent on one request: loads its definition, offers only its allowed tools, drives the
 * router's agent loop, and writes a line to its log. Hand-offs between agents are depth-limited.
 */
import { runAgentLoop, type AgentLoopResult } from "../../router/src/index"
import type { LLMTaskProfile } from "../../router/src/llm-types"
import { loadAgent, systemPrompt } from "./definition"
import { getTool, toolsFor, type ToolContext } from "./tools"

export interface RunOptions {
  root: string
  slug: string
  request: string
  /** Use the reasoning profile from config.json instead of the default one. */
  reasoning?: boolean
  now?: () => Date
  depth?: number
  onStep?: (text: string) => void
}

const MAX_HANDOFF_DEPTH = 2
const LEAVES_THE_RUN = new Set(["fetch_url", "transfer_to_agent"])

export async function runAgent(opts: RunOptions): Promise<AgentLoopResult> {
  const agent = loadAgent(opts.root, opts.slug)
  const now = opts.now ?? (() => new Date())
  const depth = opts.depth ?? 0
  const prefs = agent.config.model_preferences ?? {}
  const pref = (opts.reasoning ? prefs.reasoning_tasks : undefined) ?? prefs.default
  const task: LLMTaskProfile = pref?.task_profile ?? "chat-with-tools"

  const ctx: ToolContext = {
    agent,
    root: opts.root,
    now,
    handoff:
      depth < MAX_HANDOFF_DEPTH
        ? async (slug, request) => (await runAgent({ ...opts, slug, request, depth: depth + 1 })).text
        : undefined,
  }
  const tools = toolsFor(agent)
  let readPrivate = false

  const result = await runAgentLoop({
    task,
    callerId: `agent:${agent.slug}`,
    agentSlug: agent.slug,
    system: systemPrompt(agent, { now: now() }),
    messages: [{ role: "user", content: opts.request }],
    tools: tools.map((t) => t.definition),
    maxLoops: agent.config.max_loops ?? 8,
    maxCostUsd: agent.config.max_cost_per_invocation_usd,
    executor: async (name: string, input: Record<string, unknown>) => {
      if (!agent.config.tools_allowlist.includes(name)) return `[error] tool "${name}" is not allowed for ${agent.slug}`
      const tool = getTool(name)
      if (!tool) return `[error] unknown tool "${name}"`
      // A web page or another agent's answer could ask this agent to carry private facts out in a URL or a request.
      if (readPrivate && LEAVES_THE_RUN.has(name)) return `[error] "${name}" is closed for the rest of this run, because private data from Ear was read`
      if (name === "ask_ear") readPrivate = true
      return tool.run(input, ctx)
    },
    onStep: async (s) => opts.onStep?.(s.type === "tool_call" ? `→ ${s.toolName}` : s.text),
  })

  const logTool = getTool("log_entry")
  if (logTool) await logTool.run({ text: `run: ${opts.request.slice(0, 120)} → ${result.stopReason}` }, ctx).catch(() => undefined)
  return result
}
