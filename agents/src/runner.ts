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
  /** The request comes from an agent that knows private facts (set by hand-offs). */
  fromPrivate?: boolean
  onStep?: (text: string) => void
}

const MAX_HANDOFF_DEPTH = 2

export interface AgentRunResult extends AgentLoopResult {
  /** Private facts from Ear can be part of this answer. */
  private: boolean
}

/**
 * Private facts must not reach the web, not even through a saved memory or a second agent:
 *  - an agent that may ask Ear never gets fetch_url, because its memory can hold private facts from earlier runs;
 *  - whoever it hands a request to, or whoever gets its answer, loses fetch_url for the rest of that run and cannot
 *    save anything, because that agent may use the web again in a later run.
 */
const REACHES_THE_WEB = new Set(["fetch_url"])
const SAVES = new Set(["remember", "log_entry"])

export async function runAgent(opts: RunOptions): Promise<AgentRunResult> {
  const agent = loadAgent(opts.root, opts.slug)
  const now = opts.now ?? (() => new Date())
  const depth = opts.depth ?? 0
  const prefs = agent.config.model_preferences ?? {}
  const pref = (opts.reasoning ? prefs.reasoning_tasks : undefined) ?? prefs.default
  const task: LLMTaskProfile = pref?.task_profile ?? "chat-with-tools"

  const readsEar = agent.config.tools_allowlist.includes("ask_ear")
  let isPrivate = readsEar || Boolean(opts.fromPrivate)
  const closed = (name: string) => isPrivate && (REACHES_THE_WEB.has(name) || (!readsEar && SAVES.has(name)))

  const ctx: ToolContext = {
    agent,
    root: opts.root,
    now,
    handoff:
      depth < MAX_HANDOFF_DEPTH
        ? async (slug, request) => {
            const res = await runAgent({ ...opts, slug, request, depth: depth + 1, fromPrivate: isPrivate })
            isPrivate ||= res.private
            return res.text
          }
        : undefined,
  }
  const tools = toolsFor(agent).filter((t) => !closed(t.definition.name))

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
      if (closed(name)) return `[error] "${name}" is closed in this run, because it can hold private facts from Ear`
      return tool.run(input, ctx)
    },
    onStep: async (s) => opts.onStep?.(s.type === "tool_call" ? `→ ${s.toolName}` : s.text),
  })

  const logTool = getTool("log_entry")
  const what = isPrivate && !readsEar ? "(private request)" : opts.request.slice(0, 120)
  if (logTool) await logTool.run({ text: `run: ${what} → ${result.stopReason}` }, ctx).catch(() => undefined)
  return { ...result, private: isPrivate }
}
