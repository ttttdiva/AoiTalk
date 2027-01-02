CREATE TEMP TABLE pg_temp.ce_profiles (
  character_id TEXT PRIMARY KEY,
  config_json JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(config_json) = 'object'),
  updated_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_sessions (
  chat_id TEXT PRIMARY KEY,
  config_json JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(config_json) = 'object'),
  updated_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_memories (
  id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  character_id TEXT NOT NULL,
  type TEXT NOT NULL,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  importance DOUBLE PRECISION NOT NULL DEFAULT 0.5,
  emotional_impact DOUBLE PRECISION NOT NULL DEFAULT 0,
  confidence DOUBLE PRECISION NOT NULL DEFAULT 0.9,
  entities_json JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(entities_json) = 'array'),
  tags_json JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(tags_json) = 'array'),
  source_message_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(source_message_ids_json) = 'array'),
  source_memory_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(source_memory_ids_json) = 'array'),
  contradicts_json JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(contradicts_json) = 'array'),
  anchor_message_id TEXT,
  position BIGINT NOT NULL DEFAULT 0,
  scene_label TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL DEFAULT 'analysis',
  status TEXT NOT NULL DEFAULT 'active',
  pinned BOOLEAN NOT NULL DEFAULT FALSE,
  resolved BOOLEAN NOT NULL DEFAULT FALSE,
  consolidated_into TEXT,
  recall_count BIGINT NOT NULL DEFAULT 0,
  last_recalled_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_embeddings (
  content_hash TEXT NOT NULL,
  model_key TEXT NOT NULL,
  dim INTEGER NOT NULL CHECK (dim > 0),
  vector_blob BYTEA NOT NULL CHECK (octet_length(vector_blob) = dim::bigint * 4),
  norm DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (content_hash, model_key)
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_events (
  seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  id TEXT NOT NULL UNIQUE,
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  character_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  payload_json JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(payload_json) = 'object'),
  reason TEXT NOT NULL DEFAULT '',
  importance DOUBLE PRECISION NOT NULL DEFAULT 0,
  anchor_message_id TEXT,
  position BIGINT NOT NULL DEFAULT 0,
  idempotency_key TEXT NOT NULL UNIQUE,
  reverted BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_beliefs (
  id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  character_id TEXT NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  statement TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'observed',
  confidence DOUBLE PRECISION NOT NULL DEFAULT 0.7,
  source TEXT NOT NULL DEFAULT '',
  entities_json JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(entities_json) = 'array'),
  truth TEXT NOT NULL DEFAULT 'unknown',
  status TEXT NOT NULL DEFAULT 'active',
  anchor_message_id TEXT,
  position BIGINT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_goals (
  id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  character_id TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'intention',
  horizon TEXT NOT NULL DEFAULT 'short',
  priority DOUBLE PRECISION NOT NULL DEFAULT 0.5,
  status TEXT NOT NULL DEFAULT 'active',
  completion_criteria TEXT NOT NULL DEFAULT '',
  anchor_message_id TEXT,
  position BIGINT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_snapshots (
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  character_id TEXT NOT NULL,
  position BIGINT NOT NULL,
  fingerprint TEXT NOT NULL,
  state_json JSONB NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  created_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (chat_id, branch_id, character_id)
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_analysis_log (
  message_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'done',
  attempts BIGINT NOT NULL DEFAULT 0,
  content_hash TEXT NOT NULL DEFAULT '',
  reflected BOOLEAN NOT NULL DEFAULT FALSE,
  updated_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_runs (
  id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  status TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  stages_json JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(stages_json) = 'object'),
  started_at TIMESTAMPTZ NOT NULL,
  duration_ms BIGINT
) ON COMMIT DROP;

CREATE TEMP TABLE pg_temp.ce_retrievals (
  message_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  payload_json JSONB NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
  created_at TIMESTAMPTZ NOT NULL
) ON COMMIT DROP;

CREATE INDEX idx_ce_memories_scope ON pg_temp.ce_memories (chat_id, branch_id, character_id, status);
CREATE INDEX idx_ce_memories_anchor ON pg_temp.ce_memories (anchor_message_id);
CREATE INDEX idx_ce_memories_hash ON pg_temp.ce_memories (chat_id, branch_id, character_id, content_hash);
CREATE INDEX idx_ce_memories_recent ON pg_temp.ce_memories (chat_id, branch_id, character_id, status, position DESC);
CREATE INDEX idx_ce_memories_importance ON pg_temp.ce_memories (chat_id, branch_id, character_id, status, importance DESC);
CREATE INDEX idx_ce_memories_pinned ON pg_temp.ce_memories (chat_id, branch_id, character_id, status, pinned DESC, importance DESC);
CREATE INDEX idx_ce_events_scope ON pg_temp.ce_events (chat_id, branch_id, character_id, kind);
CREATE INDEX idx_ce_events_anchor ON pg_temp.ce_events (anchor_message_id);
CREATE INDEX idx_ce_beliefs_scope ON pg_temp.ce_beliefs (chat_id, branch_id, character_id);
CREATE INDEX idx_ce_goals_scope ON pg_temp.ce_goals (chat_id, branch_id, character_id);
CREATE INDEX idx_ce_analysis_branch ON pg_temp.ce_analysis_log (chat_id, branch_id, status);
CREATE INDEX idx_ce_runs_chat ON pg_temp.ce_runs (chat_id, started_at);
CREATE INDEX idx_ce_retrievals_chat ON pg_temp.ce_retrievals (chat_id, branch_id, created_at);
