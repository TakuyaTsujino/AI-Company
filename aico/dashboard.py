"""Owner dashboard. Reads only real DB rows; shows "no data" instead of inventing.

`serve()` runs a local HTTP server bound to 127.0.0.1 with a random owner
token required for approve/reject/stop actions. `render()` returns static HTML
(used for snapshots/reports).
"""
from __future__ import annotations

import html
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import finance, improve
from .db import connect
from .governance import decide_approval, emergency_stop, is_stopped, resume, stop_file, verify_audit_chain

CSS = """body{font-family:system-ui,sans-serif;margin:1.5rem;max-width:1200px;color:#1b1f24}
h1{font-size:1.4rem}h2{font-size:1.1rem;margin-top:1.6rem;border-bottom:1px solid #ddd}
table{border-collapse:collapse;width:100%;font-size:.85rem}td,th{border:1px solid #e1e4e8;padding:.3rem .5rem;text-align:left;vertical-align:top}
th{background:#f6f8fa}.stop{background:#b00020;color:#fff;padding:.6rem;font-weight:600}.ok{color:#116329}.bad{color:#b00020}
.muted{color:#666}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:.6rem}
.tile{border:1px solid #e1e4e8;border-radius:6px;padding:.6rem}.tile b{display:block;font-size:1.2rem}"""


def _e(x):
    return html.escape("" if x is None else str(x))


def _table(rows, cols, empty="データなし"):
    if not rows:
        return f"<p class=muted>{empty}</p>"
    h = "".join(f"<th>{_e(c)}</th>" for c in cols)
    b = "".join("<tr>" + "".join(f"<td>{_e(r[c])}</td>" for c in cols) + "</tr>" for r in rows)
    return f"<table><tr>{h}</tr>{b}</table>"


def render(conn, token: str | None = None) -> str:
    p = finance.pnl(conn)
    month_ai = finance.ai_spend_since(conn, finance.month_start())
    ok_chain, bad = verify_audit_chain(conn)
    s = [f"<!doctype html><meta charset=utf-8><title>AICO Dashboard</title><style>{CSS}</style><h1>AICO 経営ダッシュボード</h1>"]
    if is_stopped():
        s.append(f"<div class=stop>緊急停止中: {_e(stop_file().read_text())}</div>")
    counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM tasks GROUP BY status")}
    pend = conn.execute("SELECT COUNT(*) n FROM approvals WHERE status='pending'").fetchone()["n"]
    rev = "未取得 (実売上データなし)" if p["revenue_data_status"] == "not_obtained" else f"${p['revenue_verified']:.2f}"
    s.append("<div class=grid>" + "".join(
        f"<div class=tile>{k}<b>{v}</b></div>" for k, v in [
            ("確認済み売上", rev), ("総支出(計測/確認済)", f"${p['total_cost']:.4f}"),
            ("純キャッシュフロー", f"${p['net_cash_flow']:.4f}"), ("今月のAI費用", f"${month_ai:.4f}"),
            ("承認待ち", pend), ("実行中タスク", counts.get("running", 0)),
            ("失敗/ブロック", counts.get("failed", 0) + counts.get("blocked", 0)),
            ("監査ログ整合性", "OK" if ok_chain else f"改ざん検知 id={bad}")]) + "</div>")
    s.append("<p class=muted>AI費用は claude CLI の計測値(定価換算の推定)。実請求は契約プランに依存。未確認売上・推定値は利益に算入しない。</p>")

    s.append("<h2>承認待ち案件</h2>")
    rows = conn.execute("SELECT id, action_type, requested_by, artifact_id, reason, created_at FROM approvals WHERE status='pending'").fetchall()
    if rows and token:
        s.append("".join(
            f"<form method=post action='/approval/{r['id']}' style='margin:.4rem 0'><b>#{r['id']} {_e(r['action_type'])}</b> "
            f"artifact={_e(r['artifact_id'])} — {_e(r['reason'])}<input type=hidden name=token value='{token}'> "
            f"<button name=d value=approve>承認</button> <button name=d value=reject>却下</button></form>" for r in rows))
    else:
        s.append(_table(rows, ["id", "action_type", "requested_by", "artifact_id", "reason", "created_at"]))

    s.append("<h2>事業</h2>")
    s.append(_table(conn.execute("SELECT slug,name,status,kill_criteria FROM businesses ORDER BY id").fetchall(),
                    ["slug", "name", "status", "kill_criteria"]))
    s.append("<h2>ワークフロー</h2>")
    s.append(_table(conn.execute("SELECT id,workflow,status,revisions,max_revisions,round(spent_usd,4) spent_usd,budget_usd,result,updated_at"
                                 " FROM workflow_runs ORDER BY id DESC LIMIT 20").fetchall(),
                    ["id", "workflow", "status", "revisions", "max_revisions", "spent_usd", "budget_usd", "result", "updated_at"]))
    s.append("<h2>部署別タスク状況</h2>")
    s.append(_table(conn.execute("SELECT department, status, COUNT(*) n FROM tasks GROUP BY department, status ORDER BY department").fetchall(),
                    ["department", "status", "n"]))
    s.append("<h2>最近のタスク</h2>")
    s.append(_table(conn.execute("SELECT id,step,title,department,status,attempts,round(spent_usd,4) spent_usd,error,updated_at FROM tasks ORDER BY id DESC LIMIT 25").fetchall(),
                    ["id", "step", "title", "department", "status", "attempts", "spent_usd", "error", "updated_at"]))
    s.append("<h2>成果物</h2>")
    s.append(_table(conn.execute("SELECT id,kind,version,status,author_agent,path FROM artifacts ORDER BY id DESC LIMIT 20").fetchall(),
                    ["id", "kind", "version", "status", "author_agent", "path"]))
    s.append("<h2>品質レビュー</h2>")
    s.append(_table(conn.execute("SELECT id,artifact_id,reviewer_agent,method,verdict,score,created_at FROM reviews ORDER BY id DESC LIMIT 20").fetchall(),
                    ["id", "artifact_id", "reviewer_agent", "method", "verdict", "score", "created_at"]))
    s.append("<h2>財務 (P&L)</h2><pre>" + _e(json.dumps(p, ensure_ascii=False, indent=1)) + "</pre>")
    s.append("<h2>AI利用 (エージェント別)</h2>")
    s.append(_table(conn.execute("SELECT agent, runner, model, COUNT(*) runs, round(SUM(cost_usd),4) cost_usd, SUM(input_tokens) in_tok,"
                                 " SUM(output_tokens) out_tok, SUM(status='error') errors FROM agent_runs GROUP BY agent, runner, model").fetchall(),
                    ["agent", "runner", "model", "runs", "cost_usd", "in_tok", "out_tok", "errors"]))
    s.append("<h2>KPI</h2>")
    s.append(_table(conn.execute("SELECT name,value,unit,epistemic,source,measured_at FROM kpis ORDER BY id DESC LIMIT 20").fetchall(),
                    ["name", "value", "unit", "epistemic", "source", "measured_at"]))
    s.append("<h2>改善提案</h2><pre>" + _e(json.dumps(improve.metrics(conn), ensure_ascii=False, indent=1)) + "</pre>")
    s.append(_table(conn.execute("SELECT id,target,proposal,status,baseline,candidate FROM improvements ORDER BY id DESC LIMIT 10").fetchall(),
                    ["id", "target", "proposal", "status", "baseline", "candidate"]))
    s.append("<h2>リスク・エラー</h2>")
    s.append(_table(conn.execute("SELECT ts,actor,action,target,detail_json FROM audit_log WHERE action IN "
                                 "('task_error','action_blocked_no_approval','emergency_stop','policy_signed','tasks_recovered')"
                                 " ORDER BY id DESC LIMIT 15").fetchall(), ["ts", "actor", "action", "target", "detail_json"]))
    s.append("<h2>記録 (仮説・判断・学習)</h2>")
    s.append(_table(conn.execute("SELECT id,kind,title,epistemic,verification,agent,created_at FROM records ORDER BY id DESC LIMIT 15").fetchall(),
                    ["id", "kind", "title", "epistemic", "verification", "agent", "created_at"]))
    if token:
        s.append(f"<h2>緊急停止</h2><form method=post action='/stop'><input type=hidden name=token value='{token}'>"
                 "<button>全エージェント停止</button></form><form method=post action='/resume'>"
                 f"<input type=hidden name=token value='{token}'><button>再開</button></form>")
    return "".join(s)


def serve(port: int = 8787, db_path=None):
    token = secrets.token_urlsafe(16)

    class H(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            conn = connect(db_path)
            try:
                if urlparse(self.path).path == "/api/pnl":
                    return self._send(200, json.dumps(finance.pnl(conn)), "application/json")
                q = parse_qs(urlparse(self.path).query)
                self._send(200, render(conn, token if q.get("token", [""])[0] == token else None))
            finally:
                conn.close()

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(n).decode())
            if not secrets.compare_digest(form.get("token", [""])[0], token):
                return self._send(403, "forbidden")
            conn = connect(db_path)
            try:
                path = urlparse(self.path).path
                if path.startswith("/approval/"):
                    decide_approval(conn, int(path.split("/")[-1]), form.get("d", [""])[0] == "approve", "owner",
                                    "via dashboard")
                elif path == "/stop":
                    emergency_stop(conn, "owner", "dashboard button")
                elif path == "/resume":
                    resume(conn, "owner")
                self.send_response(303)
                self.send_header("Location", f"/?token={token}")
                self.end_headers()
            finally:
                conn.close()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"Dashboard: http://127.0.0.1:{port}/?token={token}  (read-only without token)")
    srv.serve_forever()
