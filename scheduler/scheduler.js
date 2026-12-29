#!/usr/bin/env node
/**
 * Fires whatever local jobs are due, then exits. launchd (or cron/systemd) starts it every minute.
 *
 * The last-run time is recorded BEFORE a job is called, so a slow job is never fired twice by an
 * overlapping run. Each request carries `Authorization: Bearer $CRON_SECRET` when that variable is set.
 * Plain Node, no dependencies: macOS blocks launchd-spawned shells from some folders; node is allowed.
 */
"use strict"
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { spawn } = require("node:child_process")
const { dueJobs, parseJobs } = require("./schedule")

const JOBS_FILE = process.env.AIOS_JOBS || path.join(os.homedir(), ".aios", "jobs.json")
/** What scheduled agents answered, one Markdown file per run. */
const REPORTS = process.env.AIOS_REPORTS || path.join(os.homedir(), ".aios", "reports")
const STATE = process.env.AIOS_SCHEDULER_STATE || path.join(os.homedir(), ".aios", "state", "scheduler.json")
const log = (msg) => console.log(`${new Date().toISOString()} [scheduler] ${msg}`)

function readState() {
  try { return JSON.parse(fs.readFileSync(STATE, "utf8")) } catch { return {} }
}
function writeState(state) {
  fs.mkdirSync(path.dirname(STATE), { recursive: true })
  const tmp = `${STATE}.${process.pid}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(state, null, 2))
  fs.renameSync(tmp, STATE)
}

async function call(job) {
  const started = Date.now()
  try {
    const headers = process.env.CRON_SECRET ? { Authorization: `Bearer ${process.env.CRON_SECRET}` } : {}
    const res = await fetch(job.url, { headers, signal: AbortSignal.timeout(job.timeoutSeconds * 1000) })
    await res.arrayBuffer().catch(() => null)
    return `${job.name} HTTP ${res.status} (${Math.round((Date.now() - started) / 1000)}s)`
  } catch (err) {
    return `${job.name} failed: ${err instanceof Error ? err.message : String(err)}`
  }
}

/** Runs an agent through its command line; the answer is saved in REPORTS. */
function runAgent(job) {
  const root = path.join(__dirname, "..")
  const args = [path.join(root, "node_modules", "tsx", "dist", "cli.mjs"), path.join(root, "agents", "src", "cli.ts"), "run", job.agent, job.request]
  const started = Date.now()
  return new Promise((resolve) => {
    let out = "", err = ""
    const child = spawn(process.execPath, args, { cwd: root, stdio: ["ignore", "pipe", "pipe"], timeout: job.timeoutSeconds * 1000 })
    child.stdout.on("data", (d) => { out += d })
    child.stderr.on("data", (d) => { err = (err + d).slice(-2000) })
    child.on("error", (e) => resolve(`${job.name} failed: ${e.message}`))
    child.on("close", (code, signal) => {
      const took = `${Math.round((Date.now() - started) / 1000)}s`
      if (code !== 0) return resolve(`${job.name} failed after ${took}: ${signal ? "timed out" : err.trim().split("\n").pop() || `exit ${code}`}`)
      try {
        fs.mkdirSync(REPORTS, { recursive: true, mode: 0o700 })
        const now = new Date(started), pad = (n) => String(n).padStart(2, "0")
        const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}`
        const file = path.join(REPORTS, `${job.name.replace(/[^\w-]+/g, "-")}-${stamp}.md`)
        fs.writeFileSync(file, out, { mode: 0o600 })
        resolve(`${job.name} ok (${took}): ${file}`)
      } catch (e) {
        resolve(`${job.name} ran, but its answer could not be saved: ${e.message}`)
      }
    })
  })
}

async function main() {
  let jobs
  try {
    jobs = parseJobs(JSON.parse(fs.readFileSync(JOBS_FILE, "utf8")))
  } catch (err) {
    log(`cannot read ${JOBS_FILE}: ${err instanceof Error ? err.message : err}`)
    process.exit(1)
  }
  const now = Date.now()
  const state = readState()
  const due = dueJobs(now, state, jobs)
  if (!due.length) return
  for (const j of due) state[j.name] = now
  writeState(state)
  for (const line of await Promise.all(due.map((j) => (j.agent ? runAgent(j) : call(j))))) log(line)
}

if (require.main === module) main()
module.exports = { call, runAgent }
