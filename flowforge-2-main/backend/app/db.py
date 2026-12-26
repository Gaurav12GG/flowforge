"""PostgreSQL access (psycopg 3 + connection pool) and schema migrations."""
import json
import uuid
from contextlib import contextmanager
from datetime import datetime

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import config

_pool = None


def pool():
    global _pool
    if _pool is None:
        _pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=config.DB_POOL_MAX,
                               kwargs={"row_factory": dict_row}, open=True, timeout=30)
    return _pool


def close():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def uid():
    return uuid.uuid4().hex[:16]


def J(v):
    """Wrap a Python value for a JSONB column."""
    return Jsonb(v, dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))


def norm(row):
    """datetime -> epoch seconds so the JSON API stays simple."""
    return {k: (v.timestamp() if isinstance(v, datetime) else v) for k, v in row.items()} if row else row


@contextmanager
def tx():
    """One transaction. Commits on success, rolls back on exception. Yields a dict-row cursor."""
    with pool().connection() as conn:
        with conn.cursor() as cur:
            yield cur


def q(sql, args=()):
    with tx() as cur:
        cur.execute(sql, args)
        return [norm(r) for r in cur.fetchall()] if cur.description else []


def q1(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql, args=()):
    with tx() as cur:
        cur.execute(sql, args)
        return cur.rowcount


# ---------------------------------------------------------------------------- migrations
MIGRATIONS = [
    ("001_init", """
CREATE TABLE users(
  id text PRIMARY KEY, email text UNIQUE NOT NULL, pw text NOT NULL, created timestamptz NOT NULL DEFAULT now());

CREATE TABLE workflows(
  id text PRIMARY KEY, user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name text NOT NULL, nodes jsonb NOT NULL DEFAULT '[]', edges jsonb NOT NULL DEFAULT '[]',
  active boolean NOT NULL DEFAULT false,
  created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now());
CREATE INDEX ix_workflows_user ON workflows(user_id, updated DESC);

CREATE TABLE credentials(
  id text PRIMARY KEY, user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name text NOT NULL, type text NOT NULL, data text NOT NULL,   -- Fernet-encrypted JSON
  created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now());
CREATE INDEX ix_credentials_user ON credentials(user_id);

-- Registered triggers of ACTIVE workflows (webhook routes + schedules). The scheduler claims due rows with
-- FOR UPDATE SKIP LOCKED, so every schedule fires exactly once even with many app instances.
CREATE TABLE workflow_triggers(
  id text PRIMARY KEY, workflow_id text NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
  user_id text NOT NULL, node_id text NOT NULL, kind text NOT NULL CHECK (kind IN ('webhook','schedule')),
  webhook_path text, webhook_method text, config jsonb NOT NULL DEFAULT '{}', config_sig text,
  next_run_at timestamptz, last_run_at timestamptz);
CREATE UNIQUE INDEX ux_trigger_webhook ON workflow_triggers(webhook_path, webhook_method) WHERE kind = 'webhook';
CREATE INDEX ix_trigger_due ON workflow_triggers(next_run_at) WHERE kind = 'schedule';
CREATE INDEX ix_trigger_wf ON workflow_triggers(workflow_id);

-- The durable job queue AND the execution history in one table.
CREATE TABLE executions(
  id text PRIMARY KEY, user_id text NOT NULL, workflow_id text NOT NULL, workflow_name text NOT NULL,
  mode text NOT NULL, status text NOT NULL CHECK (status IN ('queued','running','waiting','success','error','canceled')),
  workflow jsonb NOT NULL,            -- snapshot of the graph at start (so edits never change a running execution)
  trigger_items jsonb NOT NULL DEFAULT '[]', start_node text,
  node_order jsonb NOT NULL DEFAULT '[]', error text, error_node text, response jsonb, last_output jsonb,
  created timestamptz NOT NULL DEFAULT now(), started timestamptz, finished timestamptz,
  attempts int NOT NULL DEFAULT 0, locked_by text, locked_until timestamptz,
  resume_at timestamptz, cancel_requested boolean NOT NULL DEFAULT false);
CREATE INDEX ix_exec_user ON executions(user_id, created DESC);
CREATE INDEX ix_exec_wf ON executions(workflow_id, created DESC);
CREATE INDEX ix_exec_queue ON executions(created) WHERE status IN ('queued','running');
CREATE INDEX ix_exec_waiting ON executions(resume_at) WHERE status = 'waiting';

-- Per-node checkpoints: what makes the engine durable. A restarted worker resumes from these rows.
CREATE TABLE execution_nodes(
  execution_id text NOT NULL REFERENCES executions(id) ON DELETE CASCADE, node_id text NOT NULL,
  name text, type text, status text NOT NULL, started timestamptz, ms int, attempts int NOT NULL DEFAULT 0,
  input_count int NOT NULL DEFAULT 0, output_counts jsonb, input jsonb, output jsonb,
  error text, note text, resume_at timestamptz, continued boolean NOT NULL DEFAULT false,
  PRIMARY KEY (execution_id, node_id));

CREATE TABLE oauth_states(
  state text PRIMARY KEY, user_id text NOT NULL, credential_id text NOT NULL, verifier text NOT NULL,
  created timestamptz NOT NULL DEFAULT now());
"""),
]


def migrate():
    """Applies pending migrations under an advisory lock (safe when several instances boot together)."""
    with tx() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(727274)")
        cur.execute("CREATE TABLE IF NOT EXISTS schema_migrations(name text PRIMARY KEY, applied timestamptz NOT NULL DEFAULT now())")
        cur.execute("SELECT name FROM schema_migrations")
        done = {r["name"] for r in cur.fetchall()}
        for name, sql in MIGRATIONS:
            if name not in done:
                cur.execute(sql)
                cur.execute("INSERT INTO schema_migrations(name) VALUES (%s)", (name,))
                print(f"[db] applied migration {name}")
