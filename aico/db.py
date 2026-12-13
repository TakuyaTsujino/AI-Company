"""Persistent corporate memory: SQLite schema and connection handling.

Design notes
- WAL mode + busy_timeout so several processes (scheduler, dashboard, CLI)
  can share the DB safely.
- Every table has created_at; memory records carry agent, evidence,
  epistemic status (hypothesis / estimate / measured) and verification.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path(os.environ.get("AICO_DB", ROOT / "data" / "company.db"))

EPISTEMIC = ("hypothesis", "estimate", "measured")
VERIFICATION = ("unverified", "verified", "refuted")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS businesses (
  id INTEGER PRIMARY KEY,
  slug TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'candidate'
    CHECK (status IN ('candidate','piloting','active','paused','killed')),
  hypothesis TEXT,
  adopt_criteria TEXT,
  continue_criteria TEXT,
  kill_criteria TEXT,
  score_json TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN (
    'hypothesis','market_research','decision','product','customer_feedback',
    'strategy_success','strategy_failure','experiment','risk','lesson','note')),
  business_id INTEGER REFERENCES businesses(id),
  task_id INTEGER REFERENCES tasks(id),
  title TEXT NOT NULL,
  body TEXT,
  evidence_json TEXT,
  epistemic TEXT NOT NULL CHECK (epistemic IN ('hypothesis','estimate','measured')),
  verification TEXT NOT NULL DEFAULT 'unverified'
    CHECK (verification IN ('unverified','verified','refuted')),
  agent TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY,
  business_id INTEGER REFERENCES businesses(id),
  workflow_run_id INTEGER REFERENCES workflow_runs(id),
  step TEXT,
  title TEXT NOT NULL,
  purpose TEXT,
  department TEXT NOT NULL,
  reviewer_department TEXT,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
    'pending','running','review','approved','completed','failed','blocked','cancelled')),
  priority INTEGER NOT NULL DEFAULT 5,
  budget_usd REAL NOT NULL DEFAULT 0.5,
  spent_usd REAL NOT NULL DEFAULT 0,
  deadline TEXT,
  acceptance_criteria TEXT,
  deliverable TEXT,
  idempotency_key TEXT UNIQUE,
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 3,
  lease_owner TEXT,
  lease_expires_at TEXT,
  input_json TEXT,
  output_json TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks(status, priority);

CREATE TABLE IF NOT EXISTS task_deps (
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  depends_on INTEGER NOT NULL REFERENCES tasks(id),
  PRIMARY KEY (task_id, depends_on)
);

CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  from_status TEXT, to_status TEXT, actor TEXT, note TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_runs (
  id INTEGER PRIMARY KEY,
  workflow TEXT NOT NULL,
  business_id INTEGER REFERENCES businesses(id),
  status TEXT NOT NULL DEFAULT 'running'
    CHECK (status IN ('running','completed','failed','halted')),
  params_json TEXT,
  revisions INTEGER NOT NULL DEFAULT 0,
  max_revisions INTEGER NOT NULL DEFAULT 2,
  budget_usd REAL NOT NULL DEFAULT 2.0,
  spent_usd REAL NOT NULL DEFAULT 0,
  result TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
  id INTEGER PRIMARY KEY,
  task_id INTEGER REFERENCES tasks(id),
  workflow_run_id INTEGER REFERENCES workflow_runs(id),
  business_id INTEGER REFERENCES businesses(id),
  kind TEXT NOT NULL,
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  author_agent TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
    'draft','in_review','rejected','approved_internal','ready_for_owner',
    'owner_approved','published','archived')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY,
  artifact_id INTEGER NOT NULL REFERENCES artifacts(id),
  reviewer_agent TEXT NOT NULL,
  method TEXT NOT NULL,             -- deterministic | llm | human
  verdict TEXT NOT NULL CHECK (verdict IN ('pass','fail')),
  score REAL,
  checks_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY,
  business_id INTEGER REFERENCES businesses(id),
  task_id INTEGER REFERENCES tasks(id),
  category TEXT NOT NULL CHECK (category IN (
    'revenue','api_cost','infra_cost','production_cost','advertising_cost',
    'transaction_fee','refund','human_time')),
  amount_usd REAL NOT NULL DEFAULT 0,
  hours REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK (status IN ('estimate','unverified','verified','metered')),
  source TEXT NOT NULL,
  note TEXT,
  occurred_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_runs (
  id INTEGER PRIMARY KEY,
  task_id INTEGER REFERENCES tasks(id),
  agent TEXT NOT NULL,
  prompt_version TEXT,
  runner TEXT NOT NULL,
  model TEXT,
  session_id TEXT,
  started_at TEXT NOT NULL,
  ended_at TEXT,
  status TEXT NOT NULL DEFAULT 'running',
  cost_usd REAL NOT NULL DEFAULT 0,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  num_turns INTEGER NOT NULL DEFAULT 0,
  error TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY,
  action_type TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL,
  requested_by TEXT NOT NULL,
  task_id INTEGER REFERENCES tasks(id),
  artifact_id INTEGER REFERENCES artifacts(id),
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','approved','rejected','consumed','expired')),
  decided_by TEXT,
  decided_at TEXT,
  reason TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kpis (
  id INTEGER PRIMARY KEY,
  business_id INTEGER REFERENCES businesses(id),
  name TEXT NOT NULL,
  value REAL NOT NULL,
  unit TEXT,
  epistemic TEXT NOT NULL CHECK (epistemic IN ('hypothesis','estimate','measured')),
  source TEXT NOT NULL,
  measured_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prompt_versions (
  id INTEGER PRIMARY KEY,
  agent TEXT NOT NULL,
  version TEXT NOT NULL,
  body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'candidate'
    CHECK (status IN ('active','candidate','retired')),
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(agent, version)
);

CREATE TABLE IF NOT EXISTS improvements (
  id INTEGER PRIMARY KEY,
  target TEXT NOT NULL,
  proposal TEXT NOT NULL,
  rationale_json TEXT,
  metric TEXT,
  baseline REAL, baseline_n INTEGER,
  candidate REAL, candidate_n INTEGER,
  status TEXT NOT NULL DEFAULT 'proposed'
    CHECK (status IN ('proposed','testing','adopted','rejected')),
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  decided_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT,
  detail_json TEXT,
  prev_hash TEXT,
  hash TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    p = Path(path or os.environ.get("AICO_DB") or DEFAULT_DB)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=30, isolation_level=None)  # autocommit; explicit BEGIN
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


class tx:
    """`with tx(conn):` -> BEGIN IMMEDIATE ... COMMIT/ROLLBACK (writer lock)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
