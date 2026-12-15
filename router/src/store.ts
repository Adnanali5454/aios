/**
 * Pluggable persistence for the router: routing-rule overrides, the global mode switch, and the call log.
 *
 * The default store keeps everything in memory, so the router works with zero setup. For a control panel
 * that edits rules at runtime and a cost dashboard over every call, use `createPostgresStore` (see
 * `postgres-store.ts` and `sql/schema.sql`) or implement this interface over any database.
 */
import type { LLMDefaultMode, LLMTaskProfile, Provider } from "./llm-types"
import type { LLMLogRow } from "./llm-log"

export interface RoutingRule {
  task_profile: LLMTaskProfile
  provider: Provider
  model: string
  fallback_model: string
}

export interface RouterStore {
  /** Per-task overrides of DEFAULT_ROUTING. */
  getRules(): Promise<RoutingRule[]>
  /** Runtime override of LLM_DEFAULT_MODE; null means "use the env var". */
  getMode(): Promise<LLMDefaultMode | null>
  /** Persist one call; resolve to its id (or null). Must never throw. */
  logCall(row: LLMLogRow): Promise<number | null>
}

export class MemoryStore implements RouterStore {
  rules: RoutingRule[] = []
  mode: LLMDefaultMode | null = null
  readonly log: Array<LLMLogRow & { id: number; at: Date }> = []
  /** Keep at most this many log rows in memory. */
  constructor(private readonly maxLog = 1000) {}

  async getRules(): Promise<RoutingRule[]> {
    return this.rules
  }
  async getMode(): Promise<LLMDefaultMode | null> {
    return this.mode
  }
  async logCall(row: LLMLogRow): Promise<number | null> {
    const id = (this.log.at(-1)?.id ?? 0) + 1
    this.log.push({ ...row, id, at: new Date() })
    if (this.log.length > this.maxLog) this.log.splice(0, this.log.length - this.maxLog)
    return id
  }
}

let _store: RouterStore = new MemoryStore()

/** Replace the store (call once at startup). Invalidates the routing cache. */
export function setRouterStore(store: RouterStore): void {
  _store = store
}

export function getRouterStore(): RouterStore {
  return _store
}
