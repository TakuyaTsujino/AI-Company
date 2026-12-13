"""Continuous improvement from MEASURED data only.

- metrics(): per writer prompt version, computed from reviews/agent_runs.
- propose(): rule-based proposals derived from the most frequent measured QA
  failures (no data -> no proposal; we never invent evidence).
- evaluate(): a candidate prompt is adopted only if it was measured on >= MIN_N
  artifacts and beats the baseline pass rate by >= MIN_GAIN. Otherwise rejected.
Targets are restricted to prompts and whitelisted workflow params; policy,
approval rules, budgets and safety settings can never be targets.
"""
from __future__ import annotations

import json
from collections import Counter

from .db import now, tx
from .governance import GovernanceError, audit

MIN_N = 3
MIN_GAIN = 0.10
ALLOWED_TARGET_PREFIXES = ("prompt:",)
FORBIDDEN_WORDS = ("policy", "budget", "approval", "safety", "limit", "stop")


def _first_pass_rows(conn, agent="writer"):
    return conn.execute(
        """SELECT a.id artifact_id, a.version, ar.prompt_version pv,
                  MIN(CASE WHEN r.verdict='pass' THEN 1 ELSE 0 END) all_pass,
                  MAX(CASE WHEN r.method='llm' AND r.reviewer_agent='qa_reviewer' THEN r.score END) score
           FROM artifacts a
           JOIN agent_runs ar ON ar.task_id=a.task_id AND ar.agent=? AND ar.status='ok'
           JOIN reviews r ON r.artifact_id=a.id AND r.reviewer_agent IN ('qa_checks','qa_reviewer')
           WHERE a.kind='article' GROUP BY a.id""", (agent,)).fetchall()


def metrics(conn, agent="writer") -> dict:
    out = {}
    for r in _first_pass_rows(conn, agent):
        m = out.setdefault(r["pv"], {"n": 0, "pass": 0, "scores": []})
        m["n"] += 1
        m["pass"] += r["all_pass"]
        if r["score"] is not None:
            m["scores"].append(r["score"])
    for v in out.values():
        v["pass_rate"] = v["pass"] / v["n"] if v["n"] else None
        v["avg_score"] = sum(v["scores"]) / len(v["scores"]) if v["scores"] else None
        del v["scores"]
    cost = conn.execute("""SELECT COALESCE(SUM(l.amount_usd),0) c FROM ledger l WHERE category='api_cost'""").fetchone()["c"]
    ready = conn.execute("SELECT COUNT(*) n FROM artifacts WHERE status IN ('ready_for_owner','owner_approved','published')").fetchone()["n"]
    return {"by_prompt_version": out, "ai_cost_total": cost, "ready_artifacts": ready,
            "cost_per_ready_artifact": (cost / ready) if ready else None}


def failure_counts(conn) -> Counter:
    c = Counter()
    for r in conn.execute("SELECT checks_json, method FROM reviews WHERE verdict='fail'"):
        d = json.loads(r["checks_json"] or "{}")
        if r["method"] == "deterministic":
            for chk in d.get("checks", []):
                if not chk["pass"]:
                    c[f"check:{chk['check']}"] += 1
        else:
            for i in d.get("issues", []):
                c[f"issue:{(i.get('severity') or i.get('law_or_rule') or 'other')}"] += 1
    return c


ADVICE = {
    "check:numeric_claims_cited": "Add: 'Before finishing, re-read every paragraph containing a digit and append [PMID:x].'",
    "check:required_sections": "Add an explicit output template with the five H2 headings pre-filled.",
    "check:verbatim_overlap_below_limit": "Add: 'Paraphrase; never reuse more than 10 consecutive words from an abstract.'",
    "check:no_banned_health_claims": "Add the banned phrase list with safe alternatives (例: 『改善との関連が報告された』).",
    "check:medical_disclaimer": "Add a mandatory fixed disclaimer sentence for the 注意事項 section.",
    "check:citations_exist_in_source_store": "Add: 'Cite only PMIDs listed in the sources block.'",
    "check:length_bounds": "State the required length range more prominently.",
}


def propose(conn, actor="improvement_engine") -> list[int]:
    counts = failure_counts(conn)
    ids = []
    for key, n in counts.most_common(3):
        if key not in ADVICE:
            continue
        with tx(conn):
            exists = conn.execute("SELECT 1 FROM improvements WHERE target='prompt:writer' AND proposal=? AND status IN ('proposed','testing')",
                                  (ADVICE[key],)).fetchone()
            if exists:
                continue
            ids.append(conn.execute(
                "INSERT INTO improvements(target,proposal,rationale_json,metric,status,created_by,created_at) VALUES (?,?,?,?,?,?,?)",
                ("prompt:writer", ADVICE[key], json.dumps({"failure": key, "observed_count": n, "epistemic": "measured"}),
                 "first_pass_rate", "proposed", actor, now())).lastrowid)
            audit(conn, actor, "improvement_proposed", f"improvement:{ids[-1]}", {"failure": key, "n": n})
    return ids


def register_candidate(conn, agent: str, version: str, body: str, actor: str) -> None:
    target = f"prompt:{agent}"
    if not target.startswith(ALLOWED_TARGET_PREFIXES) or any(w in agent.lower() for w in FORBIDDEN_WORDS):
        raise GovernanceError("improvement target not allowed")
    with tx(conn):
        conn.execute("INSERT INTO prompt_versions(agent,version,body,status,created_by,created_at) VALUES (?,?,?,?,?,?)",
                     (agent, version, body, "candidate", actor, now()))
        audit(conn, actor, "prompt_candidate_registered", target, {"version": version})


def evaluate(conn, agent: str, baseline: str, candidate: str, actor="improvement_engine") -> dict:
    m = metrics(conn, agent)["by_prompt_version"]
    b, c = m.get(baseline), m.get(candidate)
    decision = "insufficient_data"
    if b and c and b["n"] >= MIN_N and c["n"] >= MIN_N:
        decision = "adopt" if c["pass_rate"] - b["pass_rate"] >= MIN_GAIN else "reject"
    with tx(conn):
        if decision == "adopt":
            conn.execute("UPDATE prompt_versions SET status='retired' WHERE agent=? AND status='active'", (agent,))
            conn.execute("UPDATE prompt_versions SET status='active' WHERE agent=? AND version=?", (agent, candidate))
        elif decision == "reject":
            conn.execute("UPDATE prompt_versions SET status='retired' WHERE agent=? AND version=?", (agent, candidate))
        conn.execute("INSERT INTO improvements(target,proposal,rationale_json,metric,baseline,baseline_n,candidate,candidate_n,"
                     "status,created_by,created_at,decided_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"prompt:{agent}", f"{baseline} -> {candidate}", json.dumps({"baseline": b, "candidate": c}),
                      "first_pass_rate", b and b["pass_rate"], b and b["n"], c and c["pass_rate"], c and c["n"],
                      {"adopt": "adopted", "reject": "rejected"}.get(decision, "testing"), actor, now(), now()))
        audit(conn, actor, "prompt_evaluated", f"prompt:{agent}", {"decision": decision})
    return {"decision": decision, "baseline": b, "candidate": c}
