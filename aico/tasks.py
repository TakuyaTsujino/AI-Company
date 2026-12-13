"""Task engine: state machine, atomic claiming with leases, crash recovery.

Guarantees
- No duplicate execution: claim is a single UPDATE ... WHERE status='pending'
  inside BEGIN IMMEDIATE; only one process can win.
- No duplicate creation: optional idempotency_key is UNIQUE.
- Crash recovery: a running task whose lease expired is returned to pending
  (or failed once max_attempts is reached). Nothing is lost on restart
  because state lives only in the DB.
- Loop prevention: max_attempts per task, workflow revision cap and budget.
"""
from __future__ import annotations

import json
import os
import socket
from datetime import datetime, timedelta, timezone

from .db import now, tx
from .governance import audit

STATUSES = ("pending", "running", "review", "approved", "completed", "failed", "blocked", "cancelled")
TERMINAL = {"completed", "failed", "cancelled"}
ALLOWED = {
    "pending": {"running", "blocked", "cancelled"},
    "running": {"review", "completed", "failed", "pending", "blocked", "cancelled"},
    "review": {"approved", "failed", "pending", "cancelled"},
    "approved": {"completed", "cancelled"},
    "blocked": {"pending", "cancelled", "failed"},
    "completed": set(), "failed": set(), "cancelled": set(),
}


class InvalidTransition(Exception):
    pass


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def create_task(conn, *, title: str, department: str, purpose: str = "", business_id=None,
                workflow_run_id=None, step=None, reviewer_department=None, priority: int = 5,
                budget_usd: float = 1.0, deadline=None, acceptance_criteria: str = "",
                deliverable: str = "", depends_on=(), idempotency_key=None,
                max_attempts: int = 3, input: dict | None = None, actor: str = "system") -> int:
    with tx(conn):
        if idempotency_key:
            r = conn.execute("SELECT id FROM tasks WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if r:
                return r["id"]
        ts = now()
        cur = conn.execute(
            """INSERT INTO tasks(business_id,workflow_run_id,step,title,purpose,department,reviewer_department,
               priority,budget_usd,deadline,acceptance_criteria,deliverable,idempotency_key,max_attempts,
               input_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (business_id, workflow_run_id, step, title, purpose, department, reviewer_department, priority,
             budget_usd, deadline, acceptance_criteria, deliverable, idempotency_key, max_attempts,
             json.dumps(input or {}, ensure_ascii=False), ts, ts))
        tid = cur.lastrowid
        for d in depends_on:
            conn.execute("INSERT INTO task_deps(task_id,depends_on) VALUES (?,?)", (tid, d))
        conn.execute("INSERT INTO task_events(task_id,from_status,to_status,actor,note,created_at) VALUES (?,?,?,?,?,?)",
                     (tid, None, "pending", actor, "created", ts))
        audit(conn, actor, "task_created", f"task:{tid}", {"title": title, "department": department})
    return tid


def _transition(conn, task_id: int, to: str, actor: str, note: str = "", **fields) -> None:
    r = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        raise KeyError(task_id)
    frm = r["status"]
    if to not in ALLOWED[frm]:
        raise InvalidTransition(f"task {task_id}: {frm} -> {to}")
    sets = ", ".join([f"{k}=?" for k in fields] + ["status=?", "updated_at=?"])
    conn.execute(f"UPDATE tasks SET {sets} WHERE id=?", (*fields.values(), to, now(), task_id))
    conn.execute("INSERT INTO task_events(task_id,from_status,to_status,actor,note,created_at) VALUES (?,?,?,?,?,?)",
                 (task_id, frm, to, actor, note[:2000], now()))


def transition(conn, task_id: int, to: str, actor: str, note: str = "", **fields) -> None:
    with tx(conn):
        _transition(conn, task_id, to, actor, note, **fields)


def ready_tasks_sql() -> str:
    return """SELECT t.* FROM tasks t WHERE t.status='pending'
              AND NOT EXISTS (SELECT 1 FROM task_deps d JOIN tasks p ON p.id=d.depends_on
                              WHERE d.task_id=t.id AND p.status NOT IN ('completed','approved'))
              ORDER BY t.priority ASC, t.id ASC"""


def claim_next(conn, owner: str | None = None, lease_seconds: int = 900, department: str | None = None):
    """Atomically claim one ready task. Returns row or None."""
    owner = owner or worker_id()
    exp = (datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")
    with tx(conn):
        for t in conn.execute(ready_tasks_sql()).fetchall():
            if department and t["department"] != department:
                continue
            cur = conn.execute(
                "UPDATE tasks SET status='running', lease_owner=?, lease_expires_at=?, attempts=attempts+1, updated_at=?"
                " WHERE id=? AND status='pending'", (owner, exp, now(), t["id"]))
            if cur.rowcount == 1:
                conn.execute("INSERT INTO task_events(task_id,from_status,to_status,actor,note,created_at) VALUES (?,?,?,?,?,?)",
                             (t["id"], "pending", "running", owner, "claimed", now()))
                return conn.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()
    return None


def recover_expired(conn, actor: str = "recovery") -> list[int]:
    """Return expired running tasks to pending, or fail them at max_attempts."""
    ts = now()
    recovered = []
    with tx(conn):
        rows = conn.execute(
            "SELECT id, attempts, max_attempts FROM tasks WHERE status='running' AND lease_expires_at < ?", (ts,)).fetchall()
        for r in rows:
            if r["attempts"] >= r["max_attempts"]:
                _transition(conn, r["id"], "failed", actor, "lease expired; max attempts reached",
                            lease_owner=None, lease_expires_at=None, error="max attempts after crash")
            else:
                _transition(conn, r["id"], "pending", actor, "lease expired; requeued",
                            lease_owner=None, lease_expires_at=None)
            recovered.append(r["id"])
        if recovered:
            audit(conn, actor, "tasks_recovered", "", {"ids": recovered})
    return recovered


def fail_or_retry(conn, task_id: int, actor: str, error: str) -> str:
    with tx(conn):
        r = conn.execute("SELECT attempts, max_attempts FROM tasks WHERE id=?", (task_id,)).fetchone()
        to = "failed" if r["attempts"] >= r["max_attempts"] else "pending"
        _transition(conn, task_id, to, actor, error, error=error[:2000], lease_owner=None, lease_expires_at=None)
    return to


def block(conn, task_id: int, actor: str, reason: str) -> None:
    transition(conn, task_id, "blocked", actor, reason, error=reason[:2000], lease_owner=None, lease_expires_at=None)


def get(conn, task_id: int):
    return conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
