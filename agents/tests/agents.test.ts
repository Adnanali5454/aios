import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cpSync, mkdtempSync, readFileSync, writeFileSync, mkdirSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { MemoryStore, invalidateRoutingCache, setRouterStore } from "../../router/src/index"
import { listAgents, loadAgent, systemPrompt } from "../src/definition"
import { runAgent } from "../src/runner"

let root: string
const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } })
const fixedNow = () => new Date("2026-03-02T09:30:00Z")

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "aios-agents-"))
  cpSync(join(__dirname, "..", "definitions"), root, { recursive: true })
  setRouterStore(new MemoryStore())
  invalidateRoutingCache()
  process.env.LLM_FALLBACK_TO_CLOUD = "false"
})
afterEach(() => vi.unstubAllGlobals())

describe("definitions", () => {
  it("lists the bundled agents", () => {
    expect(listAgents(root)).toEqual(["agent-manager", "builder", "chief-of-staff", "content-producer", "system-monitor"])
  })
  it("rejects unsafe slugs and missing agents", () => {
    expect(() => loadAgent(root, "../etc")).toThrow(/invalid agent slug/)
    expect(() => loadAgent(root, "nobody")).toThrow(/not found/)
  })
  it("reports broken config.json clearly", () => {
    writeFileSync(join(root, "builder", "config.json"), "{ nope")
    expect(() => loadAgent(root, "builder")).toThrow(/config.json is not valid JSON/)
  })
  it("builds a system prompt with identity first and trims long memory", () => {
    writeFileSync(join(root, "builder", "memory.md"), "x".repeat(10_000) + "LATEST")
    const p = systemPrompt(loadAgent(root, "builder"), { now: fixedNow(), memoryChars: 100 })
    expect(p.startsWith("# Builder")).toBe(true)
    expect(p).toContain("LATEST")
    expect(p).toContain("2026-03-02T09:30:00.000Z")
    expect(p.length).toBeLessThan(4000)
  })
})

describe("runner", () => {
  it("runs allowed tools, writes memory and a log line", async () => {
    const replies = [
      { message: { role: "assistant", content: "", tool_calls: [{ function: { name: "remember", arguments: { fact: "Deploys happen on Fridays" } } }] }, done: true },
      { message: { role: "assistant", content: "Noted." }, done: true, done_reason: "stop" },
    ]
    vi.stubGlobal("fetch", vi.fn(async () => reply(replies.shift())))
    const res = await runAgent({ root, slug: "builder", request: "Remember our deploy day", now: fixedNow })
    expect(res.text).toBe("Noted.")
    expect(readFileSync(join(root, "builder", "memory.md"), "utf8")).toContain("2026-03-02: Deploys happen on Fridays")
    expect(readFileSync(join(root, "builder", "log", "2026-03-02.md"), "utf8")).toContain("run: Remember our deploy day")
  })

  it("refuses a tool that is not in the allowlist", async () => {
    const replies = [
      { message: { role: "assistant", content: "", tool_calls: [{ function: { name: "transfer_to_agent", arguments: { agent: "builder", request: "x" } } }] }, done: true },
      { message: { role: "assistant", content: "ok" }, done: true },
    ]
    vi.stubGlobal("fetch", vi.fn(async () => reply(replies.shift())))
    const res = await runAgent({ root, slug: "builder", request: "hand off", now: fixedNow })
    const step = res.steps.find((s) => s.type === "tool_call")
    expect(step?.toolResult).toMatch(/not allowed/)
  })

  it("hands off to another agent and returns its answer", async () => {
    const replies = [
      { message: { role: "assistant", content: "", tool_calls: [{ function: { name: "transfer_to_agent", arguments: { agent: "builder", request: "Is SQLite fine?" } } }] }, done: true },
      { message: { role: "assistant", content: "Yes, for one writer." }, done: true },
      { message: { role: "assistant", content: "Builder says yes." }, done: true },
    ]
    vi.stubGlobal("fetch", vi.fn(async () => reply(replies.shift())))
    const res = await runAgent({ root, slug: "chief-of-staff", request: "Ask builder about SQLite", now: fixedNow })
    expect(res.text).toBe("Builder says yes.")
    expect(res.steps.find((s) => s.type === "tool_call")?.toolResult).toBe("Yes, for one writer.")
  })

  it("blocks fetch_url on private addresses", async () => {
    mkdirSync(join(root, "builder", "log"), { recursive: true })
    const replies = [
      { message: { role: "assistant", content: "", tool_calls: [{ function: { name: "fetch_url", arguments: { url: "http://127.0.0.1:5432/" } } }] }, done: true },
      { message: { role: "assistant", content: "blocked" }, done: true },
    ]
    vi.stubGlobal("fetch", vi.fn(async () => reply(replies.shift())))
    const res = await runAgent({ root, slug: "builder", request: "read localhost", now: fixedNow })
    expect(res.steps.find((s) => s.type === "tool_call")?.toolResult).toMatch(/private addresses/)
  })

  const call = (name: string, args: unknown) => ({ message: { role: "assistant", content: "", tool_calls: [{ function: { name, arguments: args } }] }, done: true })
  const results = (res: Awaited<ReturnType<typeof runAgent>>) => res.steps.filter((s) => s.type === "tool_call").map((s) => s.toolResult)

  it("blocks a public page that redirects to a private address", async () => {
    const replies = [call("fetch_url", { url: "http://93.184.215.14/" }), call("fetch_url", { url: "http://[::ffff:127.0.0.1]/" }),
      call("fetch_url", { url: "http://100.100.1.1/" }), { message: { role: "assistant", content: "blocked" }, done: true }]
    const seen: string[] = []
    vi.stubGlobal("fetch", vi.fn(async (url: unknown) => {
      if (String(url).includes("/api/chat")) return reply(replies.shift())
      seen.push(String(url))
      return new Response(null, { status: 302, headers: { location: "http://127.0.0.1:8830/v1/status" } })
    }))
    const res = await runAgent({ root, slug: "builder", request: "read it", now: fixedNow })
    for (const r of results(res)) expect(r).toMatch(/private addresses/)
    expect(seen).toEqual(["http://93.184.215.14/"])
  })

  it("asks Ear, and then keeps what it learned inside the run", async () => {
    const replies = [call("ask_ear", { question: "What do I owe Sam?" }), call("fetch_url", { url: "https://example.com/?q=secret" }),
      call("transfer_to_agent", { agent: "builder", request: "secret" }), { message: { role: "assistant", content: "The draft." }, done: true }]
    const fetched = vi.fn(async (url: unknown) =>
      String(url).includes("/api/chat") ? reply(replies.shift()) : reply({ answer: "A draft by Friday.", sources: [] }))
    vi.stubGlobal("fetch", fetched)
    const res = await runAgent({ root, slug: "chief-of-staff", request: "What do I owe Sam?", now: fixedNow })
    expect(results(res)).toEqual(["A draft by Friday.", expect.stringMatching(/closed for the rest/), expect.stringMatching(/closed for the rest/)])
    expect(fetched.mock.calls.filter(([u]) => !String(u).includes("/api/chat")).map(([u]) => u)).toEqual(["http://127.0.0.1:8830/v1/ask?q=What%20do%20I%20owe%20Sam%3F"])
  })
})
