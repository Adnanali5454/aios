/**
 * Anthropic pricing table — used to compute cost_usd for llm_call_log.
 *
 * Last verified: 2026-12-28 against https://www.anthropic.com/pricing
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
  /** Some models charge more for the whole call once the prompt passes this many tokens. */
  long?: { above: number; promptPerMillion: number; completionPerMillion: number }
}

const p = (promptPerMillion: number, completionPerMillion: number): PricePoint => ({ promptPerMillion, completionPerMillion })

const ANTHROPIC_PRICING: Record<string, PricePoint> = {
  "claude-fable-5-2": p(8, 40),
  "claude-opus-5-6": p(4, 20),
  "claude-opus-5-5": p(4, 20),
  "claude-opus-5": p(5, 25),
  "claude-opus-4-8": p(5, 25),
  "claude-opus-4-7": p(5, 25),
  "claude-sonnet-5-6": p(2, 10),
  "claude-sonnet-5-5": p(2, 10),
  "claude-sonnet-5": p(2, 10),
  "claude-sonnet-4-6": p(3, 15),
  "claude-haiku-5-5": { ...p(0.1, 0.5), long: { above: 100_000, promptPerMillion: 0.5, completionPerMillion: 2.5 } },
  "claude-haiku-4-5": p(1, 5),
  "claude-haiku-4-5-20251001": p(1, 5),
}

export function calculateCost(
  provider: Provider,
  model: string,
  promptTokens: number,
  completionTokens: number
): number {
  if (provider === "ollama-local") return 0
  const listed = ANTHROPIC_PRICING[model]
  if (!listed) {
    console.warn(`[llm-pricing] Unknown Anthropic model "${model}"; cost recorded as 0`)
    return 0
  }
  const price = listed.long && promptTokens > listed.long.above ? listed.long : listed
  const promptCost = (promptTokens / 1_000_000) * price.promptPerMillion
  const completionCost = (completionTokens / 1_000_000) * price.completionPerMillion
  return Number((promptCost + completionCost).toFixed(6))
}

export function knownAnthropicModels(): string[] {
  return Object.keys(ANTHROPIC_PRICING)
}
