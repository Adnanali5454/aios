-- Optional PostgreSQL tables for @aios/router (createPostgresStore). Idempotent.
CREATE TABLE IF NOT EXISTS llm_routing_rules (
  task_profile   TEXT PRIMARY KEY,
  provider       TEXT NOT NULL CHECK (provider IN ('anthropic', 'ollama-local')),
  model          TEXT NOT NULL,
  fallback_model TEXT NOT NULL,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS llm_settings (
  id           INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  default_mode TEXT CHECK (default_mode IN ('normal', 'force-local', 'force-cloud', 'dry-run')),
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS llm_call_log (
  id                BIGSERIAL PRIMARY KEY,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  caller_id         TEXT NOT NULL,
  task_profile      TEXT NOT NULL,
  provider          TEXT NOT NULL,
  model             TEXT NOT NULL,
  prompt_tokens     INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd          NUMERIC(12, 6) NOT NULL DEFAULT 0,
  latency_ms        INTEGER NOT NULL DEFAULT 0,
  tool_calls_count  INTEGER NOT NULL DEFAULT 0,
  stop_reason       TEXT,
  error             TEXT,
  forced_override   BOOLEAN NOT NULL DEFAULT false,
  fallback_used     BOOLEAN NOT NULL DEFAULT false,
  routing_reason    TEXT NOT NULL,
  session_id        TEXT,
  task_id           BIGINT,
  agent_slug        TEXT
);
CREATE INDEX IF NOT EXISTS llm_call_log_created_idx ON llm_call_log (created_at DESC);
CREATE INDEX IF NOT EXISTS llm_call_log_provider_idx ON llm_call_log (provider, created_at DESC);
