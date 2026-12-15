/**
 * Built-in agent tools. Every tool is offered to the model only if the agent's config.json allows it.
 * Add your own with `registerTool`.
 */
import { appendFileSync, mkdirSync, readFileSync, existsSync } from "node:fs"
import { join } from "node:path"
import type { LLMTool } from "../../router/src/llm-types"
import type { AgentDefinition } from "./definition"

export interface ToolContext {
  agent: AgentDefinition
  root: string
  now: () => Date
  /** Called by transfer_to_agent; the runner provides it. */
  handoff?: (slug: string, request: string) => Promise<string>
}

export interface AgentTool {
  definition: LLMTool
  run(input: Record<string, unknown>, ctx: ToolContext): Promise<string>
}

const registry = new Map<string, AgentTool>()

export function registerTool(tool: AgentTool): void {
  registry.set(tool.definition.name, tool)
}
export function getTool(name: string): AgentTool | undefined {
  return registry.get(name)
}
export function toolsFor(agent: AgentDefinition): AgentTool[] {
  return agent.config.tools_allowlist.map((n) => registry.get(n)).filter((t): t is AgentTool => Boolean(t))
}

const str = (v: unknown, max = 4000) => String(v ?? "").slice(0, max)
const day = (d: Date) => d.toISOString().slice(0, 10)

registerTool({
  definition: {
    name: "log_entry",
    description: "Write one line to today's work log for this agent (what you did, decided or are waiting on).",
    input_schema: { type: "object", properties: { text: { type: "string" } }, required: ["text"] },
  },
  async run(input, ctx) {
    const dir = join(ctx.agent.dir, "log")
    mkdirSync(dir, { recursive: true })
    const now = ctx.now()
    appendFileSync(join(dir, `${day(now)}.md`), `- ${now.toISOString().slice(11, 16)} ${str(input.text, 1000).replace(/\n/g, " ")}\n`)
    return "logged"
  },
})

registerTool({
  definition: {
    name: "remember",
    description: "Save a durable fact or decision to your memory.md so future runs know it. One short sentence.",
    input_schema: { type: "object", properties: { fact: { type: "string" } }, required: ["fact"] },
  },
  async run(input, ctx) {
    const fact = str(input.fact, 500).replace(/\n/g, " ").trim()
    if (!fact) return "[error] empty fact"
    appendFileSync(join(ctx.agent.dir, "memory.md"), `\n- ${day(ctx.now())}: ${fact}`)
    return "remembered"
  },
})

registerTool({
  definition: {
    name: "read_log",
    description: "Read this agent's work log for a day (YYYY-MM-DD, default today).",
    input_schema: { type: "object", properties: { date: { type: "string" } } },
  },
  async run(input, ctx) {
    const d = /^\d{4}-\d{2}-\d{2}$/.test(String(input.date ?? "")) ? String(input.date) : day(ctx.now())
    const p = join(ctx.agent.dir, "log", `${d}.md`)
    return existsSync(p) ? readFileSync(p, "utf8").slice(-8000) : `(no log for ${d})`
  },
})

registerTool({
  definition: {
    name: "transfer_to_agent",
    description: "Hand a self-contained request to another agent and get its answer back.",
    input_schema: { type: "object", properties: { agent: { type: "string" }, request: { type: "string" } }, required: ["agent", "request"] },
  },
  async run(input, ctx) {
    if (!ctx.handoff) return "[error] hand-offs are not available here"
    const slug = str(input.agent, 64)
    if (slug === ctx.agent.slug) return "[error] an agent cannot hand off to itself"
    return ctx.handoff(slug, str(input.request))
  },
})

registerTool({
  definition: {
    name: "fetch_url",
    description: "Fetch a public web page or JSON endpoint (GET, text only, first 20,000 characters).",
    input_schema: { type: "object", properties: { url: { type: "string" } }, required: ["url"] },
  },
  async run(input) {
    let u: URL
    try {
      u = new URL(str(input.url, 2000))
    } catch {
      return "[error] invalid URL"
    }
    if (!/^https?:$/.test(u.protocol)) return "[error] only http(s)"
    if (/^(localhost|127\.|10\.|192\.168\.|169\.254\.|\[::1\]|0\.)/.test(u.hostname) || /^172\.(1[6-9]|2\d|3[01])\./.test(u.hostname))
      return "[error] private addresses are not allowed"
    const res = await fetch(u, { signal: AbortSignal.timeout(20_000), redirect: "follow" })
    const text = await res.text()
    return `HTTP ${res.status}\n` + text.replace(/<script[\s\S]*?<\/script>|<style[\s\S]*?<\/style>/gi, "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").slice(0, 20_000)
  },
})
