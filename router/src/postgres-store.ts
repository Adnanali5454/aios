/**
 * RouterStore over PostgreSQL. Pass any client with a `query(text, params)` method (a `pg` Pool works).
 * Create the tables once with sql/schema.sql.
 */
import type { LLMDefaultMode } from "./llm-types"
import type { LLMLogRow } from "./llm-log"
import type { RouterStore, RoutingRule } from "./store"

export interface Queryable {
  query(text: string, params?: unknown[]): Promise<{ rows: any[] }>
}

export function createPostgresStore(db: Queryable): RouterStore {
  return {
    async getRules(): Promise<RoutingRule[]> {
      const r = await db.query("SELECT task_profile, provider, model, fallback_model FROM llm_routing_rules")
      return r.rows as RoutingRule[]
    },
    async getMode(): Promise<LLMDefaultMode | null> {
      const r = await db.query("SELECT default_mode FROM llm_settings WHERE id = 1 LIMIT 1")
      return (r.rows[0]?.default_mode as LLMDefaultMode | undefined) ?? null
    },
    async logCall(row: LLMLogRow): Promise<number | null> {
      try {
        const r = await db.query(
          `INSERT INTO llm_call_log (caller_id, task_profile, provider, model, prompt_tokens, completion_tokens,
             cost_usd, latency_ms, tool_calls_count, stop_reason, error, forced_override, fallback_used,
             routing_reason, session_id, task_id, agent_slug)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17) RETURNING id`,
          [row.callerId, row.taskProfile, row.provider, row.model, row.promptTokens, row.completionTokens,
           row.costUsd, row.latencyMs, row.toolCallsCount, row.stopReason, row.error, row.forcedOverride,
           row.fallbackUsed, row.routingReason, row.sessionId, row.taskId, row.agentSlug],
        )
        return Number(r.rows[0]?.id ?? 0) || null
      } catch (err) {
        console.error("[llm-log] write failed:", err instanceof Error ? err.message : err)
        return null
      }
    },
  }
}
