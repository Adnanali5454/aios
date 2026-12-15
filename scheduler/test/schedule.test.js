"use strict"
const test = require("node:test")
const assert = require("node:assert/strict")
const { dueJobs, parseJobs, MIN } = require("../schedule")

const jobs = parseJobs([
  { name: "every-minute", url: "http://127.0.0.1:3000/a", everyMinutes: 1 },
  { name: "hourly", url: "http://127.0.0.1:3000/b", everyMinutes: 60 },
  { name: "mondays", url: "http://127.0.0.1:3000/c", everyMinutes: 1440, days: [1] },
])
const monday = Date.UTC(2026, 0, 5, 12, 0, 0) // 5 Jan 2026 was a Monday
const tuesday = monday + 24 * 60 * MIN

test("never-run jobs are due, except weekday-restricted ones off their day", () => {
  assert.deepEqual(dueJobs(tuesday, {}, jobs).map((j) => j.name), ["every-minute", "hourly"])
  assert.deepEqual(dueJobs(monday, {}, jobs).map((j) => j.name), ["every-minute", "hourly", "mondays"])
})

test("interval with 20 s slack", () => {
  const last = { "every-minute": monday - 45_000, hourly: monday - 59 * MIN, mondays: monday }
  assert.deepEqual(dueJobs(monday, last, jobs).map((j) => j.name), ["every-minute"])
  assert.deepEqual(dueJobs(monday + 61 * MIN, last, jobs).map((j) => j.name), ["every-minute", "hourly"])
})

test("parseJobs rejects bad input with every problem listed", () => {
  assert.throws(() => parseJobs({}), /JSON array/)
  assert.throws(
    () => parseJobs([{ name: "a", url: "ftp://x", everyMinutes: 0 }, { name: "a", url: "http://x", everyMinutes: 1, days: [9] }]),
    (e) => /url must be http/.test(e.message) && /everyMinutes/.test(e.message) && /duplicate/.test(e.message) && /days must/.test(e.message),
  )
})

test("defaults timeoutSeconds to 120", () => {
  assert.equal(parseJobs([{ name: "x", url: "http://x", everyMinutes: 5 }])[0].timeoutSeconds, 120)
})
