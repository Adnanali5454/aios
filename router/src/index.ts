/**
 * @aios/router: local-first LLM routing with cloud fallback, cost telemetry and an agent loop.
 *
 *   import { callLLM, streamLLM, runAgentLoop, setRouterStore } from "@aios/router"
 */
export * from "./llm"
export { getRoutingDecision, getFallbackDecision, fallbackToCloudEnabled, cloudFallbackModel } from "./llm-routing"
export { calculateCost } from "./llm-pricing"
export type { LLMLogRow } from "./llm-log"
export { runAgentLoop } from "./agent-loop"
export type { AgentLoopStep, AgentLoopResult, RunAgentLoopOptions } from "./agent-loop"
export { checkBridgeHealth, ollamaBaseUrl } from "./providers/ollama-local"
export type { BridgeHealth } from "./providers/ollama-local"
export { MemoryStore, setRouterStore, getRouterStore } from "./store"
export type { RouterStore, RoutingRule } from "./store"
export { createPostgresStore } from "./postgres-store"
