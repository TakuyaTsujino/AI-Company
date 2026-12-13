"""Scheduler / executor. `tick()` is the unit of periodic execution (cron,
GitHub Actions, cloud scheduled task, or a manual call). It is safe to run
concurrently or after a crash:
- a process-level file lock makes a tick single-instance;
- expired leases are recovered first;
- each task is claimed atomically (no duplicate execution).
"""
from __future__ import annotations

import fcntl
import threading
import json
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from . import tasks as T
from . import workflow as W
from .workflows import module_for
from .sources import QuarantinedSource
from .db import connect, now, tx
from .governance import (BudgetExceeded, EmergencyStop, PolicyTampered, audit, check_running_allowed,
                         data_dir, redact)


@contextmanager
def tick_lock():
    f = open(data_dir() / "tick.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise RuntimeError("another tick is running")
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def execute(conn, runner, task, actor="executor") -> str:
    """Run one claimed task. Returns final task status."""
    run = conn.execute("SELECT * FROM workflow_runs WHERE id=?", (task["workflow_run_id"],)).fetchone() \
        if task["workflow_run_id"] else None
    if run is not None and run["status"] != "running":
        T.transition(conn, task["id"], "cancelled", actor, f"workflow {run['status']}", lease_owner=None)
        return "cancelled"
    mod = module_for(run["workflow"]) if run is not None else W
    handler = mod.HANDLERS.get(task["step"])
    if handler is None:
        T.block(conn, task["id"], actor, f"no handler for step {task['step']}")
        return "blocked"
    try:
        out = handler(conn, runner, task, run)
    except (EmergencyStop, PolicyTampered) as e:
        # Do not consume an attempt; leave work resumable.
        with tx(conn):
            conn.execute("UPDATE tasks SET attempts=MAX(attempts-1,0) WHERE id=?", (task["id"],))
            T._transition(conn, task["id"], "pending", actor, f"halted: {e}", lease_owner=None, lease_expires_at=None)
        raise
    except (BudgetExceeded, QuarantinedSource) as e:
        T.block(conn, task["id"], actor, f"{type(e).__name__}: {e}")
        if run is not None:
            W._finish(conn, run["id"], "halted", f"{type(e).__name__}: {e}")
        return "blocked"
    except Exception as e:  # noqa: BLE001
        msg = redact(f"{type(e).__name__}: {e}")
        with tx(conn):
            audit(conn, actor, "task_error", f"task:{task['id']}", {"error": msg, "trace": traceback.format_exc()[-1500:]})
        status = T.fail_or_retry(conn, task["id"], actor, msg)
        if status == "failed" and run is not None:
            W._finish(conn, run["id"], "failed", f"task {task['id']} failed: {msg}")
        return status
    T.transition(conn, task["id"], "completed", actor, "done", output_json=json.dumps(out, ensure_ascii=False),
                 lease_owner=None, lease_expires_at=None)
    if run is not None:
        mod.advance(conn, task["id"], out)  # if this crashes, reconcile() replays it (successors are idempotent)
    return "completed"


def reconcile(conn, actor="reconciler") -> list[int]:
    """Replay advance() for running workflows that have no open task (crash between complete and advance)."""
    fixed = []
    for run in conn.execute("""SELECT r.* FROM workflow_runs r WHERE r.status='running' AND NOT EXISTS
                               (SELECT 1 FROM tasks t WHERE t.workflow_run_id=r.id
                                AND t.status NOT IN ('completed','failed','cancelled'))""").fetchall():
        last = conn.execute("SELECT * FROM tasks WHERE workflow_run_id=? AND status='completed' ORDER BY id DESC LIMIT 1",
                            (run["id"],)).fetchone()
        if last is None:
            continue
        module_for(run["workflow"]).advance(conn, last["id"], json.loads(last["output_json"] or "{}"))
        fixed.append(run["id"])
        with tx(conn):
            audit(conn, actor, "workflow_reconciled", f"workflow_run:{run['id']}", {"task": last["id"]})
    return fixed


def _worker(runner, db_path, lease, budget_left, lock):
    conn = connect(db_path)
    done = []
    try:
        while True:
            with lock:
                if budget_left[0] <= 0:
                    break
                budget_left[0] -= 1
            check_running_allowed(conn)
            t = T.claim_next(conn, lease_seconds=lease)
            if t is None:
                break
            try:
                done.append((t["id"], execute(conn, runner, t)))
            except (EmergencyStop, PolicyTampered):
                raise
            except Exception as e:  # noqa: BLE001 - one bad task must not abort the tick
                with tx(conn):
                    audit(conn, "executor", "task_crash", f"task:{t['id']}", {"error": redact(str(e))})
                done.append((t["id"], f"crash: {type(e).__name__}"))
    finally:
        conn.close()
    return done


def tick(conn, runner, db_path=None, workers: int = 1) -> dict:
    policy = check_running_allowed(conn)
    lim = policy["limits"]
    workers = max(1, min(workers, lim["max_parallel_agents"]))
    with tick_lock():
        recovered = T.recover_expired(conn)
        reconciled = reconcile(conn)
        budget_left = [lim["max_tasks_per_tick"]]
        lock = threading.Lock()
        results = []
        if workers == 1:
            results = _worker(runner, db_path, lim["lease_seconds"], budget_left, lock)
        else:
            with ThreadPoolExecutor(workers) as ex:
                futs = [ex.submit(_worker, runner, db_path, lim["lease_seconds"], budget_left, lock) for _ in range(workers)]
                for f in futs:
                    results += f.result()
        with tx(conn):
            audit(conn, "scheduler", "tick", "", {"recovered": recovered, "reconciled": reconciled, "results": results})
    return {"at": now(), "recovered": recovered, "reconciled": reconciled, "executed": results}


def run_until_idle(conn, runner, db_path=None, max_ticks: int = 20, workers: int = 1) -> list:
    log = []
    for _ in range(max_ticks):
        r = tick(conn, runner, db_path, workers)
        log.append(r)
        if not r["executed"]:
            break
    return log
