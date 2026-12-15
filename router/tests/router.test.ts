import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  MemoryStore,
  callLLM,
  cloudFallbackModel,
  getRoutingDecision,
  invalidateRoutingCache,
  runAgentLoop,
  setRouterStore,
  DEFAULT_ROUTING,
} from "../src/index"

let store: MemoryStore

function ollamaReply(body: Record<string, unknown>, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } })
}

beforeEach(() => {
  store = new MemoryStore()
  setRouterStore(store)
  invalidateRoutingCache()
  delete process.env.LLM_DEFAULT_MODE
  process.env.LLM_FALLBACK_TO_CLOUD = "false"
})
afterEach(() => vi.unstubAllGlobals())

describe("routing", () => {
  it("uses the code default when no rule exists", async () => {
    const d = await getRoutingDecision({ task: "fast-extraction", messages: [], callerId: "t" })
    expect(d).toMatchObject({ provider: DEFAULT_ROUTING["fast-extraction"].provider, reason: "default" })
  })

  it("lets a store rule override the default", async () => {
    store.rules = [{ task_profile: "reasoning", provider: "anthropic", model: "claude-x", fallback_model: "claude-y" }]
    invalidateRoutingCache()
    const d = await getRoutingDecision({ task: "reasoning", messages: [], callerId: "t" })
    expect(d).toMatchObject({ provider: "anthropic", model: "claude-x", reason: "db_rule" })
  })

  it("forceProvider beats every rule and mode", async () => {
    store.mode = "force-cloud"
    invalidateRoutingCache()
    const d = await getRoutingDecision({ task: "reasoning", messages: [], callerId: "t", forceProvider: "ollama-local", forceModel: "m" })
    expect(d).toMatchObject({ provider: "ollama-local", model: "m", reason: "force_provider" })
  })

  it("force-cloud sends local tasks to their Claude fallback", async () => {
    store.mode = "force-cloud"
    invalidateRoutingCache()
    const d = await getRoutingDecision({ task: "chat-with-tools", messages: [], callerId: "t" })
    expect(d.provider).toBe("anthropic")
    expect(d.model).toBe(DEFAULT_ROUTING["chat-with-tools"].fallbackModel)
  })

  it("env LLM_DEFAULT_MODE applies when the store has no mode", async () => {
    process.env.LLM_DEFAULT_MODE = "force-local"
    const d = await getRoutingDecision({ task: "computer-use", messages: [], callerId: "t" })
    expect(d).toMatchObject({ provider: "ollama-local", reason: "force_mode_local" })
  })

  it("never falls back to a non-Claude model", () => {
    expect(cloudFallbackModel("reasoning", "qwen3:8b")).toBe(DEFAULT_ROUTING.reasoning.fallbackModel)
    expect(cloudFallbackModel("reasoning", "claude-custom")).toBe("claude-custom")
    expect(cloudFallbackModel("reasoning", null)).toBe(DEFAULT_ROUTING.reasoning.fallbackModel)
  })
})

describe("callLLM", () => {
  it("dry-run makes no network call and logs a row", async () => {
    store.mode = "dry-run"
    invalidateRoutingCache()
    const fetchSpy = vi.fn()
    vi.stubGlobal("fetch", fetchSpy)
    const r = await callLLM({ task: "reasoning", messages: [{ role: "user", content: "hi" }], callerId: "test" })
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(r.text).toContain("dry-run")
    expect(store.log).toHaveLength(1)
    expect(store.log[0]).toMatchObject({ routingReason: "dry_run", callerId: "test" })
  })

  it("calls Ollama, returns text and usage, and logs zero cost", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ollamaReply({ message: { role: "assistant", content: "hello" }, done: true, done_reason: "stop", prompt_eval_count: 12, eval_count: 3 })))
    const r = await callLLM({ task: "fast-extraction", messages: [{ role: "user", content: "hi" }], callerId: "test" })
    expect(r.text).toBe("hello")
    expect(r.usage).toMatchObject({ promptTokens: 12, completionTokens: 3, costUsd: 0 })
    expect(r.llmCallLogId).toBe(1)
    expect(store.log[0]).toMatchObject({ provider: "ollama-local", costUsd: 0, error: null })
  })

  it("surfaces an Ollama error and logs it when cloud fallback is off", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("model not found", { status: 404 })))
    await expect(callLLM({ task: "fast-extraction", messages: [{ role: "user", content: "hi" }], callerId: "t" })).rejects.toThrow(/Ollama HTTP 404/)
    expect(store.log[0]).toMatchObject({ stopReason: "error" })
  })

  it("translates Ollama tool calls into tool_use blocks", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ollamaReply({ message: { role: "assistant", content: "", tool_calls: [{ function: { name: "add", arguments: { a: 1, b: 2 } } }] }, done: true })))
    const r = await callLLM({ task: "chat-with-tools", messages: [{ role: "user", content: "1+2" }], callerId: "t",
      tools: [{ name: "add", description: "add", input_schema: { type: "object", properties: { a: { type: "number" }, b: { type: "number" } } } }] })
    expect(r.stopReason).toBe("tool_use")
    expect(r.toolUses[0]).toMatchObject({ name: "add", input: { a: 1, b: 2 } })
  })
})

describe("runAgentLoop", () => {
  it("executes tools until the model stops", async () => {
    const replies = [
      { message: { role: "assistant", content: "", tool_calls: [{ function: { name: "add", arguments: { a: 2, b: 3 } } }] }, done: true },
      { message: { role: "assistant", content: "The answer is 5." }, done: true, done_reason: "stop" },
    ]
    vi.stubGlobal("fetch", vi.fn(async () => ollamaReply(replies.shift()!)))
    const executor = vi.fn(async (_name: string, input: Record<string, unknown>) => String(Number(input.a) + Number(input.b)))
    const res = await runAgentLoop({
      task: "chat-with-tools",
      callerId: "t",
      messages: [{ role: "user", content: "2+3?" }],
      tools: [{ name: "add", input_schema: { type: "object" } }],
      executor,
    } as any)
    expect(executor).toHaveBeenCalledOnce()
    expect(res.text).toContain("5")
    expect(res.steps.some((s) => s.type === "tool_call" && s.toolResult === "5")).toBe(true)
  })
})
