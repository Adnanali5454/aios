/**
 * Routing decisions: where does a given task_profile go?
 *
 * Source of truth:
 *  1. forceProvider on the call (caller-driven, takes precedence over everything)
 *  2. runtime mode from the RouterStore (control-panel toggle)
 *  3. LLM_DEFAULT_MODE env var (boot-time default)
 *  4. per-task rules from the RouterStore (control-panel overrides)
 *  5. DEFAULT_ROUTING (code-level defaults)
 *
 * Rules and mode are cached in-process with a 30s TTL so the hot path is
 * not a database roundtrip on every call.
 */
import { getRouterStore, type RoutingRule } from "./store"
import type {
  LLMCallOptions,
  LLMDefaultMode,
  LLMTaskProfile,
  Provider,
  RoutingDecision,
} from "./llm-types"

interface RoutingTarget {
  provider: Provider
  model: string
  fallbackModel: string
}

/**
 * Hardcoded routing defaults. The DB cache layers on top.
 *
 * Defaults reflect the cost-reduction goal: 3 of 5 profiles route to the
 * local Ollama host; long-form publishing and strategic reasoning
 * stay on Claude where output quality is brand-critical.
 */
export const DEFAULT_ROUTING: Record<LLMTaskProfile, RoutingTarget> = {
  "chat-with-tools": {
    provider: "ollama-local",
    model: "qwen3.6:35b-a3b-32k",
    fallbackModel: "claude-sonnet-4-6",
  },
  // Local first; Claude is the cloud fallback when Ollama is down.
  "long-form-generation": {
    provider: "ollama-local",
    model: "qwen3.6:35b-a3b-32k",
    fallbackModel: "claude-sonnet-4-6",
  },
  "fast-extraction": {
    provider: "ollama-local",
    model: "qwen2.5:3b",
    fallbackModel: "claude-haiku-4-5-20251001",
  },
  "short-form-copy": {
    provider: "ollama-local",
    model: "qwen3.6:35b-a3b-32k",
    fallbackModel: "claude-haiku-4-5-20251001",
  },
  reasoning: {
    provider: "ollama-local",
    model: "qwen3.6:35b-a3b-32k",
    fallbackModel: "claude-sonnet-4-6",
  },
  // Vision-capable model for computer-use sessions.
  "computer-use": {
    provider: "anthropic",
    model: "claude-sonnet-4-6",
    fallbackModel: "claude-sonnet-4-6",
  },
}

const CACHE_TTL_MS = 30_000

type RuleRow = RoutingRule

interface CacheState {
  rules: Map<LLMTaskProfile, RuleRow>
  mode: LLMDefaultMode
  expiresAt: number
}

let _cache: CacheState | null = null
let _inflight: Promise<CacheState> | null = null

function bootMode(): LLMDefaultMode {
  const raw = (process.env.LLM_DEFAULT_MODE || "normal").toLowerCase()
  if (raw === "force-local" || raw === "force-cloud" || raw === "dry-run" || raw === "normal") {
    return raw
  }
  console.warn(`[llm-routing] Unknown LLM_DEFAULT_MODE="${raw}", defaulting to "normal"`)
  return "normal"
}

async function loadCache(): Promise<CacheState> {
  const store = getRouterStore()
  const [ruleRows, dbMode] = await Promise.all([
    store.getRules().catch((err: unknown) => {
      console.error("[llm-routing] failed to read routing rules:", err)
      return [] as RuleRow[]
    }),
    store.getMode().catch((err: unknown) => {
      console.error("[llm-routing] failed to read mode:", err)
      return null
    }),
  ])

  const rules = new Map<LLMTaskProfile, RuleRow>()
  for (const r of ruleRows as RuleRow[]) {
    rules.set(r.task_profile, r)
  }

  const mode: LLMDefaultMode = dbMode ?? bootMode()

  return { rules, mode, expiresAt: Date.now() + CACHE_TTL_MS }
}

async function getCache(): Promise<CacheState> {
  if (_cache && _cache.expiresAt > Date.now()) return _cache
  if (_inflight) return _inflight
  _inflight = loadCache()
    .then((c) => {
      _cache = c
      return c
    })
    .finally(() => {
      _inflight = null
    })
  return _inflight
}

/**
 * Invalidate the cache immediately. Called by the admin UI after writing
 * routing-rules or settings changes so edits take effect on the next call
 * rather than waiting up to 30s.
 */
export function invalidateRoutingCache(): void {
  _cache = null
}

function targetFor(task: LLMTaskProfile, rules: Map<LLMTaskProfile, RuleRow>): {
  target: RoutingTarget
  fromDb: boolean
} {
  const rule = rules.get(task)
  if (rule) {
    return {
      target: { provider: rule.provider, model: rule.model, fallbackModel: rule.fallback_model },
      fromDb: true,
    }
  }
  return { target: DEFAULT_ROUTING[task], fromDb: false }
}

/**
 * Resolve the routing decision for one call. Pure of side effects on the
 * call log — the caller writes the log row after the LLM responds.
 */
export async function getRoutingDecision(opts: LLMCallOptions): Promise<RoutingDecision> {
  const cache = await getCache()
  const { target, fromDb } = targetFor(opts.task, cache.rules)

  // 1. Caller-supplied forceProvider always wins.
  if (opts.forceProvider) {
    const model =
      opts.forceModel ??
      (opts.forceProvider === target.provider ? target.model : target.fallbackModel)
    return {
      provider: opts.forceProvider,
      model,
      reason: "force_provider",
      forcedOverride: true,
      fallbackUsed: false,
    }
  }

  // 2. Global mode overrides (dry-run handled by caller; here we return a marker).
  if (cache.mode === "dry-run") {
    return {
      provider: target.provider,
      model: target.model,
      reason: "dry_run",
      forcedOverride: true,
      fallbackUsed: false,
    }
  }
  if (cache.mode === "force-cloud") {
    return {
      provider: "anthropic",
      model: target.provider === "anthropic" ? target.model : target.fallbackModel,
      reason: "force_mode_cloud",
      forcedOverride: true,
      fallbackUsed: false,
    }
  }
  if (cache.mode === "force-local") {
    return {
      provider: "ollama-local",
      model:
        target.provider === "ollama-local" ? target.model : DEFAULT_ROUTING[opts.task].model,
      reason: "force_mode_local",
      forcedOverride: true,
      fallbackUsed: false,
    }
  }

  // 3. Normal mode: rule table override or code default.
  return {
    provider: target.provider,
    model: target.model,
    reason: fromDb ? "db_rule" : "default",
    forcedOverride: false,
    fallbackUsed: false,
  }
}

/**
 * After a primary call fails on the local bridge, build the Anthropic
 * fallback decision. The caller decides whether to use it (gated by
 * LLM_FALLBACK_TO_CLOUD and not forceProvider=ollama-local).
 */
/**
 * The fallback goes to Anthropic, so it has to be a Claude model. A rule
 * whose fallback names a local model would turn each Ollama hiccup into a
 * 404 from Anthropic, so such values are replaced with the code default.
 */
export function cloudFallbackModel(task: LLMTaskProfile, configured: string | null | undefined): string {
  return configured && configured.startsWith("claude-") ? configured : DEFAULT_ROUTING[task].fallbackModel
}

export async function getFallbackDecision(opts: LLMCallOptions): Promise<RoutingDecision> {
  const cache = await getCache()
  const { target } = targetFor(opts.task, cache.rules)
  return {
    provider: "anthropic",
    model: cloudFallbackModel(opts.task, target.fallbackModel),
    reason: "fallback_bridge_error",
    forcedOverride: false,
    fallbackUsed: true,
  }
}

export function fallbackToCloudEnabled(): boolean {
  return (process.env.LLM_FALLBACK_TO_CLOUD ?? "true").toLowerCase() !== "false"
}
