#!/usr/bin/env node
/**
 * Keeps the self-hosted stack alive across reboots, power cuts and crashes.
 *
 * The chain is: Docker Desktop -> Postgres container -> Next.js server ->
 * tunnel -> the public URL. launchd already restarts the two launchd jobs, and
 * the container is `restart=unless-stopped`, but neither of those helps if
 * Docker Desktop itself never starts (for example after a power cut). A site
 * can then keep serving cached pages while every database-backed feature is
 * broken, so nothing looks wrong from outside.
 *
 * This runs every two minutes, checks each link in order, and repairs the
 * first thing it finds broken. Order matters: there is no point restarting the
 * web server while the database it needs is still down.
 *
 * Written in JavaScript on purpose. macOS TCC blocks a launchd-spawned
 * /bin/bash from reading anything under ~/Documents, but allows node — a shell
 * version of this silently fails to start.
 *
 * Run manually:  node scheduler/watchdog.js [--verbose]
 */
"use strict"

const { execFileSync, execFile } = require("node:child_process")
const net = require("node:net")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")

const VERBOSE = process.argv.includes("--verbose")

/**
 * Configuration: ~/.aios/watchdog.json (or $AIOS_WATCHDOG_CONFIG), every key optional.
 * {
 *   "dbPort": 5432, "appPort": 3000, "container": "aios-db",
 *   "webJob": "dev.aios.web", "tunnelJob": "dev.aios.tunnel",
 *   "publicUrl": "https://example.com/", "deployMarker": "~/Sites/example/state/switching"
 * }
 */
function loadConfig() {
  const file = process.env.AIOS_WATCHDOG_CONFIG || path.join(os.homedir(), ".aios", "watchdog.json")
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"))
  } catch {
    return {}
  }
}
const CFG = loadConfig()
const expand = (p) => (p && p.startsWith("~") ? path.join(os.homedir(), p.slice(1)) : p)

const LOG = path.join(os.homedir(), "Library", "Logs", "aios-watchdog.log")
const STATE = path.join(os.homedir(), "Library", "Application Support", "aios", "watchdog-state.json")

const DB_PORT = Number(CFG.dbPort || 5432)
const APP_PORT = Number(CFG.appPort || 3000)
const CONTAINER = CFG.container || "aios-db"
const WEB_JOB = CFG.webJob || "dev.aios.web"
const TUNNEL_JOB = CFG.tunnelJob || "dev.aios.tunnel"
const PUBLIC_URL = CFG.publicUrl || ""
/**
 * While a deploy switches releases (the deploy script creates this marker for
 * those few seconds), the web server is restarted on purpose; the watchdog
 * leaves it alone rather than fight the deploy. A marker older than this is
 * treated as stale.
 */
const DEPLOY_SWITCHING = expand(CFG.deployMarker || "~/.aios/state/switching")
const DEPLOY_SWITCH_MAX_AGE_MS = 5 * 60 * 1000

function deployInProgress() {
  try {
    return Date.now() - fs.statSync(DEPLOY_SWITCHING).mtimeMs < DEPLOY_SWITCH_MAX_AGE_MS
  } catch {
    return false
  }
}

/**
 * A repair is only attempted if the last one for that key was more than this
 * long ago. Without it a genuinely broken service would be restarted every two
 * minutes forever, which turns a small fault into a restart loop and buries the
 * real error.
 */
const REPAIR_COOLDOWN_MS = 10 * 60 * 1000

function log(level, msg) {
  const line = `${new Date().toISOString()} [${level}] ${msg}\n`
  try {
    fs.mkdirSync(path.dirname(LOG), { recursive: true })
    fs.appendFileSync(LOG, line)
  } catch {
    /* logging must never be the thing that breaks the watchdog */
  }
  if (VERBOSE || level !== "ok") process.stdout.write(line)
}

function loadState() {
  try {
    return JSON.parse(fs.readFileSync(STATE, "utf8"))
  } catch {
    return { lastRepair: {} }
  }
}

function saveState(state) {
  try {
    fs.mkdirSync(path.dirname(STATE), { recursive: true })
    fs.writeFileSync(STATE, JSON.stringify(state, null, 2))
  } catch {
    /* non-fatal */
  }
}

/**
 * Single-instance lock. launchd will not run two copies of the same job, but a
 * manual run alongside the scheduled one could otherwise have two processes
 * both trying to start Docker.
 */
const LOCK = path.join(os.tmpdir(), "aios-watchdog.lock")
function acquireLock() {
  try {
    const pid = fs.readFileSync(LOCK, "utf8").trim()
    if (pid) {
      try {
        process.kill(Number(pid), 0) // signal 0 only tests for existence
        return false // a live process still holds it
      } catch {
        /* stale lock from a killed run — fall through and take it */
      }
    }
  } catch {
    /* no lock file */
  }
  try {
    fs.writeFileSync(LOCK, String(process.pid))
    return true
  } catch {
    return true // never let lock trouble stop the health check
  }
}
function releaseLock() {
  try {
    if (fs.readFileSync(LOCK, "utf8").trim() === String(process.pid)) fs.unlinkSync(LOCK)
  } catch {
    /* non-fatal */
  }
}

const state = loadState()

function canRepair(key) {
  const last = state.lastRepair?.[key] ?? 0
  return Date.now() - last > REPAIR_COOLDOWN_MS
}

function markRepair(key) {
  state.lastRepair = state.lastRepair || {}
  state.lastRepair[key] = Date.now()
  saveState(state)
}

function sh(cmd, args, timeout = 30000) {
  try {
    return execFileSync(cmd, args, { timeout, stdio: ["ignore", "pipe", "pipe"] }).toString().trim()
  } catch {
    return null
  }
}

/** Fire and forget — used for launches that take longer than we want to block on. */
function shAsync(cmd, args) {
  try {
    const child = execFile(cmd, args, () => {})
    child.unref()
  } catch {
    /* non-fatal */
  }
}

function tcpOpen(port, timeoutMs = 3000) {
  return new Promise((resolve) => {
    const socket = new net.Socket()
    const done = (ok) => {
      socket.destroy()
      resolve(ok)
    }
    socket.setTimeout(timeoutMs)
    socket.once("connect", () => done(true))
    socket.once("timeout", () => done(false))
    socket.once("error", () => done(false))
    socket.connect(port, "127.0.0.1")
  })
}

async function httpOk(url, timeoutMs = 20000) {
  const out = sh(
    "/usr/bin/curl",
    ["-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", String(Math.ceil(timeoutMs / 1000)), url],
    timeoutMs + 5000,
  )
  return out !== null && /^(2|3)\d\d$/.test(out)
}

const DOCKER = "/usr/local/bin/docker"
const dockerBin = fs.existsSync(DOCKER) ? DOCKER : "/opt/homebrew/bin/docker"

function dockerUp() {
  return sh(dockerBin, ["info", "--format", "{{.ServerVersion}}"], 8000) !== null
}

/**
 * Polls until `fn` is true or the budget runs out.
 *
 * Deliberately deadline-based rather than attempt-based: each probe can block
 * for its own timeout, so "60 attempts, 3s apart" was really "up to 18
 * minutes". A wall-clock budget is the only thing that actually bounds it.
 */
async function waitFor(fn, budgetMs, delayMs) {
  const deadline = Date.now() + budgetMs
  for (;;) {
    if (await fn()) return true
    if (Date.now() >= deadline) return false
    await new Promise((r) => setTimeout(r, delayMs))
  }
}

async function main() {
  const problems = []

  // ---- 1. Docker Desktop -------------------------------------------------
  if (!dockerUp()) {
    problems.push("docker down")
    if (canRepair("docker")) {
      log("warn", "Docker daemon is down — launching Docker Desktop")
      markRepair("docker")
      shAsync("/usr/bin/open", ["-a", "Docker"])
      // Docker Desktop is slow from cold but not five-minutes slow.
      const up = await waitFor(async () => dockerUp(), 240000, 3000)
      log(up ? "info" : "error", up ? "Docker daemon came up" : "Docker daemon did NOT come up within 4 minutes")
      if (!up) return finish(problems)
    } else {
      log("warn", "Docker down but within repair cooldown — leaving it alone")
      return finish(problems)
    }
  }

  // ---- 2. Postgres container --------------------------------------------
  const running = sh(dockerBin, ["ps", "--filter", `name=${CONTAINER}`, "--format", "{{.Names}}"], 15000)
  if (running !== CONTAINER) {
    problems.push("db container not running")
    if (canRepair("container")) {
      log("warn", `${CONTAINER} not running — starting it`)
      markRepair("container")
      sh(dockerBin, ["start", CONTAINER], 60000)
    }
  }

  // ---- 3. Postgres actually accepting connections ------------------------
  const dbOk = await waitFor(() => tcpOpen(DB_PORT), 30000, 2000)
  if (!dbOk) {
    problems.push(`postgres not listening on ${DB_PORT}`)
    log("error", `Postgres is not accepting connections on ${DB_PORT}`)
    // Restarting the web server against a dead database achieves nothing.
    return finish(problems)
  }

  // ---- 4. The site itself -------------------------------------------------
  const appOk = await httpOk(`http://127.0.0.1:${APP_PORT}/`)
  if (!appOk && deployInProgress()) {
    log("info", "App not responding, but a deploy is switching releases; leaving it to the deploy")
  } else if (!appOk) {
    problems.push("app not responding")
    if (canRepair("web")) {
      log("warn", "App not responding locally — restarting the website job")
      markRepair("web")
      sh("/bin/launchctl", ["kickstart", "-k", `gui/${process.getuid()}/${WEB_JOB}`], 30000)
      const back = await waitFor(() => httpOk(`http://127.0.0.1:${APP_PORT}/`), 90000, 2000)
      log(back ? "info" : "error", back ? "App recovered" : "App still down after restart")
    }
  }

  // ---- 5. The public URL, through the tunnel ------------------------------
  // Checked last: it is the only test that proves the whole chain, but it is
  // also the one that can fail for reasons outside this machine.
  const publicOk = !PUBLIC_URL || (await httpOk(PUBLIC_URL))   // no public URL configured: nothing to check
  if (!publicOk) {
    problems.push("public URL unreachable")
    if (canRepair("tunnel")) {
      log("warn", "Public URL unreachable — restarting the tunnel")
      markRepair("tunnel")
      sh("/bin/launchctl", ["kickstart", "-k", `gui/${process.getuid()}/${TUNNEL_JOB}`], 30000)
      const back = await waitFor(() => httpOk(PUBLIC_URL), 60000, 3000)
      log(back ? "info" : "error", back ? "Public URL recovered" : "Public URL still unreachable")
    }
  }

  return finish(problems)
}

function finish(problems) {
  if (problems.length === 0) log("ok", "all checks passed")
  else log("warn", `finished with problems: ${problems.join("; ")}`)
}

if (!acquireLock()) {
  log("info", "another watchdog run is still in progress — skipping this tick")
  process.exit(0)
}
process.on("exit", releaseLock)
main()
  .catch((e) => log("error", `watchdog crashed: ${e && e.message}`))
  .finally(releaseLock)
