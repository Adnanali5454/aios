/**
 * Anthropic pricing table — used to compute cost_usd for llm_call_log.
 *
 * Last verified: 2026-05-19 against https://www.anthropic.com/pricing
 * Update this table when Anthropic changes prices.
 *
 * Local provider returns 0 (your own hardware).
 * Unknown models return 0 and log a warning — better to under-report than
 * to write garbage cost data to the dashboard.
 */
import type { Provider } from "./llm-types"

interface PricePoint {
  promptPerMillion: number
  completionPerMillion: number
}

const ANTHROPIC_PRICING: Record<string, PricePoint> = {
  // Sonnet 4.6 — $3 / $15 per million tokens
  "claude-sonnet-4-6": { promptPerMillion: 3.0, completionPerMillion: 15.0 },
  // Haiku 4.5 — $1 / $5 per million tokens
  "claude-haiku-4-5-20251001": { promptPerMillion: 1.0, completionPerMillion: 5.0 },
  "claude-haiku-4-5": { promptPerMillion: 1.0, completionPerMillion: 5.0 },
  // Opus 4.7 — kept for completeness in case routing rules promote calls
  "claude-opus-4-7": { promptPerMillion: 15.0, completionPerMillion: 75.0 },
}

export function calculateCost(
  provider: Provider,
  model: string,
  promptTokens: number,
  completionTokens: number
): number {
  if (provider === "ollama-local") return 0
  const price = ANTHROPIC_PRICING[model]
  if (!price) {
    console.warn(`[llm-pricing] Unknown Anthropic model "${model}"; cost recorded as 0`)
    return 0
  }
  const promptCost = (promptTokens / 1_000_000) * price.promptPerMillion
  const completionCost = (completionTokens / 1_000_000) * price.completionPerMillion
  return Number((promptCost + completionCost).toFixed(6))
}

export function knownAnthropicModels(): string[] {
  return Object.keys(ANTHROPIC_PRICING)
}
