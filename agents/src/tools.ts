/**
 * Built-in agent tools. Every tool is offered to the model only if the agent's config.json allows it.
 * Add your own with `registerTool`.
 */
import { appendFileSync, mkdirSync, readFileSync, existsSync } from "node:fs"
import { join } from "node:path"
import { lookup } from "node:dns/promises"
import { BlockList, isIP } from "node:net"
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
    const dir = join(ctx.agent.stateDir, "log")
    mkdirSync(dir, { recursive: true, mode: 0o700 })
    const now = ctx.now()
    appendFileSync(join(dir, `${day(now)}.md`), `- ${now.toISOString().slice(11, 16)} ${str(input.text, 1000).replace(/\n/g, " ")}\n`, { mode: 0o600 })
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
    mkdirSync(ctx.agent.stateDir, { recursive: true, mode: 0o700 })
    appendFileSync(join(ctx.agent.stateDir, "memory.md"), `\n- ${day(ctx.now())}: ${fact}`, { mode: 0o600 })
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
    const p = join(ctx.agent.stateDir, "log", `${d}.md`)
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

const PRIVATE = new BlockList()
for (const [net, bits] of [["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8], ["169.254.0.0", 16], ["172.16.0.0", 12], ["192.168.0.0", 16]] as const)
  PRIVATE.addSubnet(net, bits, "ipv4")
for (const [net, bits] of [["::", 127], ["fc00::", 7], ["fe80::", 10]] as const) PRIVATE.addSubnet(net, bits, "ipv6")

/** Loopback, home network, link-local and Tailscale (100.64/10), by the address a name resolves to and not by its spelling. */
async function isPrivate(hostname: string): Promise<boolean> {
  const host = hostname.replace(/^\[|\]$/g, "")
  if (/(^|\.)localhost$|\.(local|internal|ts\.net)$/i.test(host)) return true
  const addresses = isIP(host) ? [{ address: host }] : await lookup(host, { all: true }).catch(() => [])
  return addresses.some(({ address }) => PRIVATE.check(address, isIP(address) === 6 ? "ipv6" : "ipv4"))
}

registerTool({
  definition: {
    name: "ask_ear",
    description:
      "Ask AIOS Ear, the owner's private memory of their conversations: open to-dos and promises, meetings, people, what was said or decided and when. Ask one full question in plain words.",
    input_schema: { type: "object", properties: { question: { type: "string" } }, required: ["question"] },
  },
  async run(input) {
    const question = str(input.question, 1000).trim()
    if (!question) return "[error] empty question"
    // Ear answers this endpoint on the same machine only, from summaries (no raw transcripts), with its local model.
    const base = (process.env.EAR_URL || "http://127.0.0.1:8830").replace(/\/+$/, "")
    const res = await fetch(`${base}/v1/ask?q=${encodeURIComponent(question)}`, { signal: AbortSignal.timeout(180_000) }).catch((e: unknown) => e as Error)
    if (res instanceof Error) return `[error] Ear is not reachable (${res.message})`
    if (!res.ok) return `[error] Ear answered HTTP ${res.status}`
    const { answer, sources } = (await res.json()) as { answer?: string; sources?: unknown[] }
    if (!answer) return "[error] Ear gave no answer"
    return sources?.length ? `${answer}\n\nSources: ${JSON.stringify(sources).slice(0, 3000)}` : answer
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
    // Redirects are followed by hand, so that a public page cannot send the agent to a private address.
    let res: Response
    for (let hop = 0; ; hop++) {
      if (!/^https?:$/.test(u.protocol)) return "[error] only http(s)"
      if (await isPrivate(u.hostname)) return "[error] private addresses are not allowed"
      res = await fetch(u, { signal: AbortSignal.timeout(20_000), redirect: "manual" })
      const next = res.status >= 300 && res.status < 400 ? res.headers.get("location") : null
      if (!next) break
      if (hop >= 5) return "[error] too many redirects"
      try {
        u = new URL(next, u)
      } catch {
        return "[error] invalid redirect"
      }
    }
    const text = await res.text()
    return `HTTP ${res.status}\n` + text.replace(/<script[\s\S]*?<\/script>|<style[\s\S]*?<\/style>/gi, "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").slice(0, 20_000)
  },
})
