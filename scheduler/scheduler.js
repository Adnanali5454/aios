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
const { dueJobs, parseJobs } = require("./schedule")

const JOBS_FILE = process.env.AIOS_JOBS || path.join(os.homedir(), ".aios", "jobs.json")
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
  for (const line of await Promise.all(due.map(call))) log(line)
}

if (require.main === module) main()
module.exports = { call }
