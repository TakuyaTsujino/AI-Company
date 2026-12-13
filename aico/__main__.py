"""AICO command line.  python -m aico <command>

Owner-only commands (approve, reject, resume, policy-sign, restore) are blocked
for Claude Code by the PreToolUse hook (.claude/hooks/guard.py); the owner runs
them in their own terminal.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import finance, improve, memory, sources
from . import workflow as W
from .db import connect, now
from .governance import (data_dir, decide_approval, emergency_stop, resume, sign_policy, verify_audit_chain, audit)
from .db import tx


def _p(x):
    print(json.dumps(x, ensure_ascii=False, indent=1, default=str))


def cmd_status(conn, a):
    from .governance import is_stopped, load_policy, PolicyTampered
    try:
        load_policy(conn); pol = "signed"
    except PolicyTampered as e:
        pol = f"HALT: {e}"
    _p({"stopped": is_stopped(), "policy": pol,
        "tasks": {r["status"]: r["n"] for r in conn.execute("SELECT status,COUNT(*) n FROM tasks GROUP BY status")},
        "workflows": [dict(r) for r in conn.execute("SELECT id,status,revisions,round(spent_usd,4) spent,result FROM workflow_runs ORDER BY id DESC LIMIT 5")],
        "pending_approvals": [dict(r) for r in conn.execute("SELECT id,action_type,artifact_id FROM approvals WHERE status='pending'")],
        "ai_spend_month_usd": round(finance.ai_spend_since(conn, finance.month_start()), 4),
        "audit_chain_ok": verify_audit_chain(conn)[0]})


def main(argv=None):
    ap = argparse.ArgumentParser(prog="aico")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init")
    sp.add_parser("policy-sign")
    sp.add_parser("status")
    s = sp.add_parser("start-science"); s.add_argument("--topic", required=True); s.add_argument("--pmids", required=True)
    s.add_argument("--business", default="science_explainer_jp"); s.add_argument("--budget", type=float)
    t = sp.add_parser("tick"); t.add_argument("--workers", type=int, default=1); t.add_argument("--until-idle", action="store_true")
    s = sp.add_parser("stop"); s.add_argument("--reason", default="manual")
    sp.add_parser("resume")
    for n in ("approve", "reject"):
        s = sp.add_parser(n); s.add_argument("id", type=int); s.add_argument("--reason", default="")
    s = sp.add_parser("ledger-add"); s.add_argument("--category", required=True); s.add_argument("--amount", type=float, default=0)
    s.add_argument("--hours", type=float, default=0); s.add_argument("--status", required=True); s.add_argument("--source", required=True)
    s.add_argument("--business"); s.add_argument("--note", default="")
    s = sp.add_parser("kpi-add"); s.add_argument("--name", required=True); s.add_argument("--value", type=float, required=True)
    s.add_argument("--epistemic", required=True); s.add_argument("--source", required=True); s.add_argument("--business"); s.add_argument("--unit", default="")
    s = sp.add_parser("pnl"); s.add_argument("--business")
    s = sp.add_parser("import-source"); s.add_argument("json_file")
    s = sp.add_parser("fetch-source"); s.add_argument("pmid")
    s = sp.add_parser("dashboard"); s.add_argument("--port", type=int, default=8787)
    s = sp.add_parser("report"); s.add_argument("--out", default="data/dashboard.html")
    sp.add_parser("backup")
    s = sp.add_parser("restore"); s.add_argument("file")
    sp.add_parser("improve")
    sp.add_parser("audit-verify")
    s = sp.add_parser("start-video"); s.add_argument("--topic", required=True); s.add_argument("--pmid", required=True)
    s.add_argument("--angle", default=""); s.add_argument("--business", default="video_science_shorts")
    s = sp.add_parser("cycle", help="cloud cycle: restore memory if empty -> tick until idle -> persist")
    s.add_argument("--no-push", action="store_true")
    sp.add_parser("persist")
    s = sp.add_parser("import-analytics"); s.add_argument("csv"); s.add_argument("--source", required=True)
    s.add_argument("--business", default="video_science_shorts")
    sp.add_parser("video-summary")
    s = sp.add_parser("rerender"); s.add_argument("run_id", type=int)
    sp.add_parser("sync-approvals", help="apply owner decisions committed on GitHub main under control/approvals/")
    s = sp.add_parser("export-snapshot"); s.add_argument("--dir", default="data/snapshot")
    s = sp.add_parser("import-snapshot"); s.add_argument("--dir", default="data/snapshot")
    a = ap.parse_args(argv)
    conn = connect()

    if a.cmd == "init":
        print("DB ready at", conn.execute("PRAGMA database_list").fetchone()["file"])
    elif a.cmd == "policy-sign":
        print("policy signed:", sign_policy(conn))
    elif a.cmd == "status":
        cmd_status(conn, a)
    elif a.cmd == "start-science":
        bid = memory.business_id(conn, a.business)
        _p({"workflow_run_id": W.start(conn, topic=a.topic, pmids=[x.strip() for x in a.pmids.split(",")],
                                       business_id=bid, budget_usd=a.budget)})
    elif a.cmd == "tick":
        from .runtime import make_runner
        from .scheduler import run_until_idle, tick
        r = make_runner()
        _p(run_until_idle(conn, r, workers=a.workers) if a.until_idle else tick(conn, r, workers=a.workers))
    elif a.cmd == "stop":
        emergency_stop(conn, "owner", a.reason); print("STOPPED")
    elif a.cmd == "resume":
        resume(conn, "owner"); print("RESUMED")
    elif a.cmd in ("approve", "reject"):
        decide_approval(conn, a.id, a.cmd == "approve", "owner", a.reason); print(a.cmd, a.id)
    elif a.cmd == "ledger-add":
        _p({"id": finance.record(conn, category=a.category, amount_usd=a.amount, hours=a.hours, status=a.status,
                                 source=a.source, business_id=memory.business_id(conn, a.business) if a.business else None,
                                 note=a.note, actor="owner")})
    elif a.cmd == "kpi-add":
        _p({"id": memory.record_kpi(conn, name=a.name, value=a.value, epistemic=a.epistemic, source=a.source, unit=a.unit,
                                    business_id=memory.business_id(conn, a.business) if a.business else None)})
    elif a.cmd == "pnl":
        _p(finance.pnl(conn, memory.business_id(conn, a.business) if a.business else None))
    elif a.cmd == "import-source":
        _p({"saved": str(sources.save(json.loads(Path(a.json_file).read_text())))})
    elif a.cmd == "fetch-source":
        _p({"saved": str(sources.save(sources.fetch_eutils(a.pmid)))})
    elif a.cmd == "dashboard":
        from .dashboard import serve
        serve(a.port)
    elif a.cmd == "report":
        from .dashboard import render
        Path(a.out).write_text(render(conn)); print("wrote", a.out)
    elif a.cmd == "backup":
        d = data_dir() / "backups"; d.mkdir(exist_ok=True)
        out = d / f"company_{now().replace(':', '').replace('+0000', 'Z')}.db"
        dst = sqlite3.connect(out); conn.backup(dst); dst.close()
        with tx(conn):
            audit(conn, "owner", "backup", str(out), {})
        print("backup:", out)
    elif a.cmd == "restore":
        src = sqlite3.connect(a.file); src.backup(conn); src.close()
        with tx(conn):
            audit(conn, "owner", "restore", a.file, {})
        print("restored from", a.file)
    elif a.cmd == "improve":
        _p({"proposals": improve.propose(conn), "metrics": improve.metrics(conn),
            "failures": improve.failure_counts(conn).most_common(10)})
    elif a.cmd == "export-snapshot":
        from .snapshot import export_snapshot
        _p(export_snapshot(conn, Path(a.dir)))
    elif a.cmd == "import-snapshot":
        from .snapshot import import_snapshot
        _p(import_snapshot(conn, Path(a.dir)))
    elif a.cmd == "start-video":
        from .video import workflow as VW
        _p({"workflow_run_id": VW.start(conn, topic=a.topic, pmid=a.pmid, angle=a.angle,
                                        business_id=memory.business_id(conn, a.business))})
    elif a.cmd == "cycle":
        from .persist import PersistRefused, persist
        from .runtime import make_runner
        from .scheduler import run_until_idle
        from .snapshot import import_snapshot
        out = {}
        if not conn.execute("SELECT COUNT(*) n FROM audit_log").fetchone()["n"] and Path("data/snapshot/audit_log.jsonl").exists():
            out["restored"] = import_snapshot(conn, Path("data/snapshot"))
        from .approvals_git import sync
        out["approvals"] = sync(conn)
        out["ticks"] = run_until_idle(conn, make_runner())
        try:
            out["persist"] = persist(conn, push=not a.no_push)
        except PersistRefused as e:
            out["persist"] = f"REFUSED: {e}"
        _p(out)
    elif a.cmd == "persist":
        from .persist import persist
        _p(persist(conn))
    elif a.cmd == "import-analytics":
        from .analytics import import_csv
        _p({"metrics_recorded": import_csv(conn, Path(a.csv), a.source, memory.business_id(conn, a.business))})
    elif a.cmd == "sync-approvals":
        from .approvals_git import sync
        _p(sync(conn))
    elif a.cmd == "rerender":
        from .video import workflow as VW
        _p({"task_id": VW.rerender(conn, a.run_id)})
    elif a.cmd == "video-summary":
        from .analytics import summary
        _p(summary(conn))
    elif a.cmd == "audit-verify":
        _p({"ok_and_first_bad_id": verify_audit_chain(conn)})


if __name__ == "__main__":
    sys.exit(main())
