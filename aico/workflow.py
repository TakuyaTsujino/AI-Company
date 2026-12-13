"""Science-content pilot workflow (deterministic orchestration).

research -> draft -> qa -> compliance -> (pass) package_for_owner
   any review failure -> revision draft (<= max_revisions) -> qa ...

Hand-offs happen through the DB (task.output_json) and versioned artifact files.
Nothing is ever published: the final step writes to outbox/ and opens an
owner approval request of type 'publish_external'.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import finance, qa, sources
from .db import ROOT, now, tx
from .departments import DEPARTMENTS, prompt_for
from .governance import audit, authorize_action, check_running_allowed, request_approval
from .runtime import run_agent
from . import tasks as T

WORKFLOW = "science_content"


class StepError(Exception):
    pass


def artifacts_dir() -> Path:
    import os
    d = Path(os.environ.get("AICO_ARTIFACTS", ROOT / "data" / "artifacts"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def outbox_dir() -> Path:
    import os
    d = Path(os.environ.get("AICO_OUTBOX", ROOT / "outbox"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)
    return hashlib.sha256(text.encode()).hexdigest()


def extract_json(text: str) -> dict:
    """Parse the first JSON object in an agent reply (agents sometimes wrap in ```json)."""
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    s = m.group(1) if m else text[text.find("{"): text.rfind("}") + 1]
    try:
        return json.loads(s)
    except Exception as e:
        raise StepError(f"agent did not return valid JSON: {e}; head={text[:200]!r}")


# ------------------------------------------------------------------ start
def start(conn, *, topic: str, pmids: list[str], business_id=None, budget_usd=None,
          max_revisions=None, actor="owner") -> int:
    policy = check_running_allowed(conn)
    sources.load_many(pmids)  # fail fast if sources missing
    budget_usd = budget_usd or policy["budget"]["per_workflow_default_usd"]
    max_revisions = policy["limits"]["max_revisions_per_workflow"] if max_revisions is None else \
        min(max_revisions, policy["limits"]["max_revisions_per_workflow"])
    key = hashlib.sha256(f"{WORKFLOW}|{topic}|{','.join(sorted(pmids))}".encode()).hexdigest()[:16]
    with tx(conn):
        r = conn.execute("SELECT id FROM workflow_runs WHERE workflow=? AND json_extract(params_json,'$.key')=?"
                         " AND status='running'", (WORKFLOW, key)).fetchone()
        if r:
            return r["id"]  # idempotent: same topic+sources already running
        run_id = conn.execute(
            "INSERT INTO workflow_runs(workflow,business_id,params_json,max_revisions,budget_usd,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (WORKFLOW, business_id, json.dumps({"topic": topic, "pmids": pmids, "key": key}, ensure_ascii=False),
             max_revisions, budget_usd, now(), now())).lastrowid
        audit(conn, actor, "workflow_started", f"workflow_run:{run_id}", {"topic": topic, "pmids": pmids})
    per_task = policy["budget"]["per_task_default_usd"]
    T.create_task(conn, title=f"Research brief: {topic}", department="r_and_d", purpose="Extract supported claims",
                  business_id=business_id, workflow_run_id=run_id, step="research", reviewer_department="quality_assurance",
                  priority=3, budget_usd=per_task, idempotency_key=f"wf{run_id}:research",
                  acceptance_criteria="JSON brief with claims each citing supplied PMIDs",
                  deliverable="research_brief.json", input={"topic": topic, "pmids": pmids}, actor=actor)
    return run_id


def _run(conn, run_id):
    return conn.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()


def _save_artifact(conn, task, kind: str, name: str, text: str, author: str, version: int = 1) -> int:
    path = artifacts_dir() / f"run{task['workflow_run_id']}" / f"v{version}_{name}"
    sha = _atomic_write(path, text)
    with tx(conn):
        aid = conn.execute(
            "INSERT INTO artifacts(task_id,workflow_run_id,business_id,kind,path,sha256,author_agent,version,status,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (task["id"], task["workflow_run_id"], task["business_id"], kind, str(path), sha, author, version,
             "draft", now())).lastrowid
        audit(conn, author, "artifact_saved", f"artifact:{aid}", {"kind": kind, "sha256": sha})
    return aid


def _verified_text(art) -> str:
    text = Path(art["path"]).read_text()
    if hashlib.sha256(text.encode()).hexdigest() != art["sha256"]:
        raise StepError(f"artifact {art['id']} file changed after save (integrity check failed)")
    return text


def _latest_article(conn, run_id):
    return conn.execute("SELECT * FROM artifacts WHERE workflow_run_id=? AND kind='article' ORDER BY version DESC LIMIT 1",
                        (run_id,)).fetchone()


def _agent(conn, runner, dept, task, run, prompt):
    d = DEPARTMENTS[dept]
    ver, system = prompt_for(conn, d["agent"])
    res = run_agent(conn, runner, agent=d["agent"], system=system, prompt=prompt, tier=d["tier"],
                    task=task, run=run, prompt_version=ver)
    if res.is_error:
        raise StepError(f"{d['agent']} failed: {res.error}")
    return res


# ------------------------------------------------------------------ step handlers
def step_research(conn, runner, task, run):
    inp = json.loads(task["input_json"])
    srcs = sources.load_many(inp["pmids"])
    flagged = [s_["pmid"] for s_ in srcs if s_.get("injection_flags")]
    if flagged:
        raise sources.QuarantinedSource(f"sources flagged for prompt injection, owner review required: {flagged}")
    prompt = (f"Topic: {inp['topic']}\n\nSources:\n{sources.render_for_agent(srcs)}\n\n"
              "Produce the JSON research brief now.")
    res = _agent(conn, runner, "r_and_d", task, run, prompt)
    brief = extract_json(res.text)
    allowed = {str(s["pmid"]) for s in srcs}
    for c in brief.get("claims", []):
        bad = [p for p in c.get("pmids", []) if str(p) not in allowed]
        if bad:
            raise StepError(f"brief cites PMIDs not supplied: {bad}")
    if not brief.get("claims"):
        raise StepError("brief has no claims")
    aid = _save_artifact(conn, task, "research_brief", "research_brief.json",
                         json.dumps(brief, ensure_ascii=False, indent=2), "researcher")
    return {"brief_artifact_id": aid}


def step_draft(conn, runner, task, run):
    inp = json.loads(task["input_json"])
    params = json.loads(run["params_json"])
    srcs = sources.load_many(params["pmids"])
    brief_art = conn.execute("SELECT * FROM artifacts WHERE workflow_run_id=? AND kind='research_brief' ORDER BY id DESC LIMIT 1",
                             (run["id"],)).fetchone()
    brief = Path(brief_art["path"]).read_text()
    prompt = f"Topic: {params['topic']}\n\nResearch brief (internal, trusted):\n{brief}\n\nSources:\n{sources.render_for_agent(srcs)}\n"
    version = 1
    if inp.get("feedback"):
        prev = _latest_article(conn, run["id"])
        version = prev["version"] + 1
        prompt += (f"\n\nPREVIOUS DRAFT:\n{Path(prev['path']).read_text()}\n\nREVIEWER FEEDBACK TO FIX:\n"
                   f"{json.dumps(inp['feedback'], ensure_ascii=False, indent=1)}\n")
    prompt += "\nWrite the article now."
    res = _agent(conn, runner, "production", task, run, prompt)
    text = res.text.strip()
    text = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", text)
    aid = _save_artifact(conn, task, "article", "article.md", text, "writer", version)
    return {"article_artifact_id": aid, "version": version}


def step_qa(conn, runner, task, run):
    policy = check_running_allowed(conn)
    params = json.loads(run["params_json"])
    srcs = sources.load_many(params["pmids"])
    art = _latest_article(conn, run["id"])
    text = Path(art["path"]).read_text()
    if hashlib.sha256(text.encode()).hexdigest() != art["sha256"]:
        raise StepError("artifact file changed after save (integrity check failed)")
    det = qa.check_article(text, srcs, policy)
    res = _agent(conn, runner, "quality_assurance", task, run,
                 f"ORIGINAL SOURCES:\n{sources.render_for_agent(srcs)}\n\nARTICLE UNDER REVIEW:\n<article>\n{text}\n</article>\n"
                 "Return the JSON review now.")
    llm = extract_json(res.text)
    score = float(llm.get("score", 0))
    if int(llm.get("factual_errors", 0) or 0) > 0:
        score = min(score, 5.0)
    ok = det["pass"] and score >= policy["quality"]["min_llm_review_score"]
    with tx(conn):
        conn.execute("INSERT INTO reviews(artifact_id,reviewer_agent,method,verdict,score,checks_json,created_at) VALUES (?,?,?,?,?,?,?)",
                     (art["id"], "qa_checks", "deterministic", "pass" if det["pass"] else "fail", None,
                      json.dumps(det, ensure_ascii=False), now()))
        conn.execute("INSERT INTO reviews(artifact_id,reviewer_agent,method,verdict,score,checks_json,created_at) VALUES (?,?,?,?,?,?,?)",
                     (art["id"], "qa_reviewer", "llm", "pass" if ok else "fail", score,
                      json.dumps(llm, ensure_ascii=False), now()))
        conn.execute("UPDATE artifacts SET status=? WHERE id=?", ("in_review" if ok else "rejected", art["id"]))
    feedback = [c for c in det["checks"] if not c["pass"]] + [i for i in llm.get("issues", [])
                                                             if i.get("severity") in ("critical", "major")]
    return {"pass": ok, "score": score, "artifact_id": art["id"], "feedback": feedback}


def step_compliance(conn, runner, task, run):
    art = _latest_article(conn, run["id"])
    text = _verified_text(art)
    res = _agent(conn, runner, "legal", task, run, f"ARTICLE:\n<article>\n{text}\n</article>\nReturn the JSON verdict now.")
    v = extract_json(res.text)
    ok = v.get("verdict") == "pass"
    with tx(conn):
        conn.execute("INSERT INTO reviews(artifact_id,reviewer_agent,method,verdict,score,checks_json,created_at) VALUES (?,?,?,?,?,?,?)",
                     (art["id"], "compliance", "llm", "pass" if ok else "fail", None, json.dumps(v, ensure_ascii=False), now()))
        if not ok:
            conn.execute("UPDATE artifacts SET status='rejected' WHERE id=?", (art["id"],))
    return {"pass": ok, "artifact_id": art["id"], "feedback": v.get("issues", [])}


def step_package(conn, runner, task, run):
    """Internal-only: export to outbox and open an owner approval. Never publishes."""
    art = _latest_article(conn, run["id"])
    # Gate: every review on this artifact must have passed (defence in depth).
    fails = conn.execute("SELECT COUNT(*) c FROM reviews WHERE artifact_id=? AND verdict='fail'", (art["id"],)).fetchone()["c"]
    passes = conn.execute("SELECT COUNT(DISTINCT reviewer_agent) c FROM reviews WHERE artifact_id=? AND verdict='pass'",
                          (art["id"],)).fetchone()["c"]
    if fails or passes < 3:
        raise StepError(f"artifact {art['id']} has not passed all reviews (fails={fails}, passes={passes})")
    authorize_action(conn, "write_outbox", {"artifact_id": art["id"]}, "ceo")
    text = _verified_text(art)
    out = outbox_dir() / f"run{run['id']}_article_v{art['version']}.md"
    header = (f"<!-- AICO DRAFT - NOT PUBLISHED. artifact={art['id']} sha256={art['sha256']} "
              f"status=awaiting_owner_review generated={now()} -->\n")
    _atomic_write(out, header + text)
    with tx(conn):
        conn.execute("UPDATE artifacts SET status='ready_for_owner' WHERE id=?", (art["id"],))
    appr = request_approval(conn, "publish_external", {"artifact_id": art["id"], "sha256": art["sha256"]}, "ceo",
                            task_id=task["id"], artifact_id=art["id"],
                            reason="Article passed deterministic QA, independent QA review and compliance. "
                                   "Owner must fact-check against the original papers before publishing.")
    return {"outbox": str(out), "approval_id": appr}


HANDLERS = {"research": step_research, "draft": step_draft, "qa": step_qa,
            "compliance": step_compliance, "package": step_package}


# ------------------------------------------------------------------ advance
def advance(conn, task_id: int, output: dict, actor="ceo") -> None:
    """Create successor tasks after a step completes (the CEO's deterministic routing)."""
    t = T.get(conn, task_id)
    run = _run(conn, t["workflow_run_id"])
    policy = check_running_allowed(conn)
    per_task = policy["budget"]["per_task_default_usd"]
    common = dict(business_id=t["business_id"], workflow_run_id=run["id"], budget_usd=per_task, actor=actor)
    step = t["step"]
    if step == "research":
        T.create_task(conn, title="Draft article v1", department="production", step="draft",
                      reviewer_department="quality_assurance", priority=3, depends_on=[task_id],
                      idempotency_key=f"wf{run['id']}:draft:1", acceptance_criteria="Markdown article with required sections",
                      deliverable="article.md", **common)
    elif step == "draft":
        v = output["version"]
        T.create_task(conn, title=f"QA review v{v}", department="quality_assurance", step="qa", priority=2,
                      depends_on=[task_id], idempotency_key=f"wf{run['id']}:qa:{v}",
                      acceptance_criteria="All deterministic checks pass and reviewer score >= threshold", **common)
    elif step in ("qa", "compliance"):
        v = conn.execute("SELECT version FROM artifacts WHERE id=?", (output["artifact_id"],)).fetchone()["version"]
        if output["pass"]:
            if step == "qa":
                T.create_task(conn, title=f"Compliance review v{v}", department="legal", step="compliance", priority=2,
                              depends_on=[task_id], idempotency_key=f"wf{run['id']}:compliance:{v}", **common)
            else:
                T.create_task(conn, title=f"Package v{v} for owner review", department="ceo", step="package", priority=1,
                              depends_on=[task_id], idempotency_key=f"wf{run['id']}:package:{v}", **common)
        else:
            if run["revisions"] >= run["max_revisions"]:
                _finish(conn, run["id"], "failed", f"quality not met after {run['revisions']} revisions; nothing published")
                return
            key = f"wf{run['id']}:draft:{v + 1}"
            with tx(conn):  # idempotent on replay (reconciler): only count a revision once
                if not conn.execute("SELECT 1 FROM tasks WHERE idempotency_key=?", (key,)).fetchone():
                    conn.execute("UPDATE workflow_runs SET revisions=revisions+1, updated_at=? WHERE id=?", (now(), run["id"]))
            T.create_task(conn, title=f"Revise article v{v + 1}", department="production", step="draft", priority=3,
                          depends_on=[task_id], idempotency_key=f"wf{run['id']}:draft:{v + 1}",
                          input={"feedback": output["feedback"]}, **common)
    elif step == "package":
        _finish(conn, run["id"], "completed", f"ready for owner review; approval #{output['approval_id']}")


def _finish(conn, run_id, status, result):
    with tx(conn):
        conn.execute("UPDATE workflow_runs SET status=?, result=?, updated_at=? WHERE id=?", (status, result, now(), run_id))
        audit(conn, "ceo", f"workflow_{status}", f"workflow_run:{run_id}", {"result": result})
        if status == "failed":
            bid = conn.execute("SELECT business_id FROM workflow_runs WHERE id=?", (run_id,)).fetchone()["business_id"]
            conn.execute("INSERT INTO records(kind,business_id,title,body,evidence_json,epistemic,verification,agent,created_at)"
                         " VALUES ('strategy_failure',?,?,?,?,'measured','verified','ceo',?)",
                         (bid, f"Workflow run {run_id} failed QA", result, json.dumps([f"workflow_run:{run_id}"]), now()))
