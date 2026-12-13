"""Durable, diff-friendly snapshot of the whole DB as JSONL (one file per table).
Cloud containers are ephemeral: commit data/snapshot/ to git to keep corporate memory.
import_snapshot only loads into an EMPTY database (never merges/overwrites)."""
from __future__ import annotations

import json
from pathlib import Path

from .db import tx

TABLES = ["meta", "businesses", "workflow_runs", "tasks", "task_deps", "task_events", "records", "artifacts",
          "reviews", "ledger", "agent_runs", "approvals", "kpis", "prompt_versions", "improvements", "audit_log"]


def export_snapshot(conn, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for t in TABLES:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")]
        (out_dir / f"{t}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        counts[t] = len(rows)
    return counts


def import_snapshot(conn, in_dir: Path) -> dict:
    if conn.execute("SELECT COUNT(*) n FROM audit_log").fetchone()["n"]:
        raise RuntimeError("target DB is not empty; refusing to import")
    counts = {}
    with tx(conn):
        conn.execute("PRAGMA defer_foreign_keys=ON")
        for t in TABLES:
            f = in_dir / f"{t}.jsonl"
            if not f.exists():
                continue
            n = 0
            for line in f.read_text().splitlines():
                r = json.loads(line)
                cols = ",".join(r)
                conn.execute(f"INSERT INTO {t}({cols}) VALUES ({','.join('?' * len(r))})", tuple(r.values()))
                n += 1
            counts[t] = n
    return counts
