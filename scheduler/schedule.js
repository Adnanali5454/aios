/**
 * Which jobs are due. Pure (no I/O), so the timing rules are unit-tested.
 *
 * Jobs live in ~/.aios/jobs.json (or $AIOS_JOBS), for example:
 * [
 *   { "name": "agent-schedules", "url": "http://127.0.0.1:3000/api/cron/agent-schedules", "everyMinutes": 1 },
 *   { "name": "daily-digest",    "url": "http://127.0.0.1:3000/api/cron/digest", "everyMinutes": 1440, "days": [1,2,3,4,5] }
 * ]
 * `days` uses UTC weekdays (0 = Sunday). `timeoutSeconds` defaults to 120.
 */
"use strict"
const MIN = 60 * 1000

/** @typedef {{ name: string, url: string, everyMinutes: number, timeoutSeconds?: number, days?: number[] }} Job */

/**
 * Validate and normalise raw job objects. Throws with every problem listed.
 * @param {unknown} raw
 * @returns {Job[]}
 */
function parseJobs(raw) {
  if (!Array.isArray(raw)) throw new Error("jobs file must be a JSON array")
  const errors = []
  const names = new Set()
  const jobs = raw.map((j, i) => {
    const where = `job #${i + 1}`
    if (!j || typeof j !== "object") { errors.push(`${where}: not an object`); return null }
    if (typeof j.name !== "string" || !j.name.trim()) errors.push(`${where}: name is required`)
    else if (names.has(j.name)) errors.push(`${where}: duplicate name "${j.name}"`)
    else names.add(j.name)
    try { const u = new URL(j.url); if (!/^https?:$/.test(u.protocol)) throw 0 } catch { errors.push(`${where}: url must be http(s)`) }
    if (!(Number(j.everyMinutes) >= 1)) errors.push(`${where}: everyMinutes must be >= 1`)
    if (j.days !== undefined && (!Array.isArray(j.days) || j.days.some((d) => !Number.isInteger(d) || d < 0 || d > 6)))
      errors.push(`${where}: days must be weekday numbers 0-6`)
    return { name: j.name, url: j.url, everyMinutes: Number(j.everyMinutes), timeoutSeconds: Number(j.timeoutSeconds || 120), days: j.days }
  })
  if (errors.length) throw new Error(errors.join("\n"))
  return /** @type {Job[]} */ (jobs)
}

/**
 * Jobs due now. A job is due once its interval has passed since it last ran (with 20 s slack, so a launchd
 * tick landing a little early still counts). A job that never ran is due immediately, except weekday-restricted
 * ones, which wait for their day.
 * @param {number} now epoch ms
 * @param {Record<string, number>} lastRun epoch ms by job name
 * @param {Job[]} jobs
 */
function dueJobs(now, lastRun, jobs) {
  const day = new Date(now).getUTCDay()
  return jobs.filter((j) => {
    if (j.days && !j.days.includes(day)) return false
    const last = lastRun[j.name]
    return !last || now - last >= j.everyMinutes * MIN - 20_000
  })
}

module.exports = { MIN, parseJobs, dueJobs }
