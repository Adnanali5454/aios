#!/usr/bin/env node
/**
 * aios-agent: talk to a file-based agent from the terminal.
 *
 *   npx tsx agents/src/cli.ts list
 *   npx tsx agents/src/cli.ts run chief-of-staff "Plan my week from the open to-dos"
 *   npx tsx agents/src/cli.ts run builder --reasoning "Review this architecture: ..."
 *
 * AIOS_AGENTS_DIR overrides the definitions folder (point it into your Obsidian vault to edit agents there).
 * AIOS_AGENT_STATE overrides where memory and logs are written (default for the bundled agents: ~/.aios/agents).
 */
import { resolve } from "node:path"
import { BUNDLED_AGENTS, listAgents } from "./definition"
import { runAgent } from "./runner"

const root = resolve(process.env.AIOS_AGENTS_DIR || BUNDLED_AGENTS)

async function main(argv: string[]): Promise<number> {
  const [cmd, slug, ...rest] = argv
  if (cmd === "list") {
    for (const a of listAgents(root)) console.log(a)
    return 0
  }
  if (cmd === "run" && slug) {
    const reasoning = rest.includes("--reasoning")
    const request = rest.filter((r) => r !== "--reasoning").join(" ").trim()
    if (!request) {
      console.error("usage: aios-agent run <slug> [--reasoning] <request>")
      return 2
    }
    const res = await runAgent({ root, slug, request, reasoning, onStep: (t) => t.startsWith("→") && console.error(t) })
    console.log(res.text)
    if (res.stopReason === "max_loops" || res.stopReason === "max_cost") console.error(`stopped early: ${res.stopReason}`)
    return res.stopReason === "error" || res.stopReason === "refusal" ? 1 : 0
  }
  console.error("usage: aios-agent list | run <slug> [--reasoning] <request>")
  return 2
}

main(process.argv.slice(2)).then((code) => process.exit(code), (err) => {
  console.error(err instanceof Error ? err.message : err)
  process.exit(1)
})
