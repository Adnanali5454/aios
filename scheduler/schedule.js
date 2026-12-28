/**
 * Which jobs are due. Pure (no I/O), so the timing rules are unit-tested.
 *
 * Jobs live in ~/.aios/jobs.json (or $AIOS_JOBS), for example:
 * [
 *   { "name": "agent-schedules", "url": "http://127.0.0.1:3000/api/cron/agent-schedules", "everyMinutes": 1 },
 *   { "name": "daily-digest",    "url": "http://127.0.0.1:3000/api/cron/digest", "everyMinutes": 1440, "days": [1,2,3,4,5] }
 * ]
 * `days` uses UTC weekdays (0 = Sunday). `timeoutSeconds` defaults to 120 (agent jobs: 600).
 *
 * A job can also run an agent, and can run at a time of day (this machine's clock; `days` are then local weekdays too):
 *   { "name": "morning-plan", "agent": "chief-of-staff", "request": "Plan my day.", "at": "07:30", "days": [1,2,3,4,5] }
 * If the machine was asleep at that time, the job still runs up to three hours late, and otherwise waits for the next day.
 */
"use strict"
const MIN = 60 * 1000
const LATE_MS = 3 * 60 * MIN

/** @typedef {{ name: string, url?: string, agent?: string, request?: string, at?: string, everyMinutes?: number, timeoutSeconds?: number, days?: number[] }} Job */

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
    if (j.agent !== undefined) {
      if (typeof j.agent !== "string" || !/^[a-z0-9][a-z0-9-]{0,62}$/.test(j.agent)) errors.push(`${where}: agent must be an agent's folder name`)
      if (typeof j.request !== "string" || !j.request.trim()) errors.push(`${where}: an agent job needs a request`)
      if (j.url !== undefined) errors.push(`${where}: give either url or agent, not both`)
    } else {
      try { const u = new URL(j.url); if (!/^https?:$/.test(u.protocol)) throw 0 } catch { errors.push(`${where}: url must be http(s)`) }
    }
    if (j.at !== undefined) {
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(j.at)) errors.push(`${where}: at must be a time like 07:30`)
      if (j.everyMinutes !== undefined) errors.push(`${where}: give either at or everyMinutes, not both`)
    } else if (!(Number(j.everyMinutes) >= 1)) errors.push(`${where}: everyMinutes must be >= 1`)
    if (j.days !== undefined && (!Array.isArray(j.days) || j.days.some((d) => !Number.isInteger(d) || d < 0 || d > 6)))
      errors.push(`${where}: days must be weekday numbers 0-6`)
    return {
      name: j.name, url: j.url, agent: j.agent, request: j.request, at: j.at, days: j.days,
      everyMinutes: j.at === undefined ? Number(j.everyMinutes) : undefined,
      timeoutSeconds: Number(j.timeoutSeconds || (j.agent ? 600 : 120)),
    }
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
    if (j.at) {
      const [h, m] = j.at.split(":").map(Number)
      const t = new Date(now)
      if (j.days && !j.days.includes(t.getDay())) return false
      const at = t.setHours(h, m, 0, 0)
      return now >= at && now - at < LATE_MS && !(lastRun[j.name] >= at)
    }
    if (j.days && !j.days.includes(day)) return false
    const last = lastRun[j.name]
    return !last || now - last >= j.everyMinutes * MIN - 20_000
  })
}

module.exports = { MIN, parseJobs, dueJobs }
