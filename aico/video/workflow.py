"""Video division workflow (deterministic orchestration), one run = one video.

script -> script_review -> render -> media_qa -> package
            \\_ fail -> revised script (<= max_revisions) -> script_review ...

- LLM agents (no tools) only write/review the script. Rendering and media QA are code ($0).
- Artifacts are content-addressed per task (path includes task id) and every
  consumer verifies sha256 before use.
- `package` never posts anywhere: it copies the approved file to media/ and opens
  a `publish_external` approval. Posting is a separate, not-implemented step.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from .. import sources
from .. import tasks as T
from ..db import ROOT, now, tx
from ..departments import DEPARTMENTS, prompt_for
from ..governance import audit, authorize_action, check_running_allowed, request_approval
from ..runtime import run_agent
from ..workflow import StepError, _finish, extract_json
from . import media_qa, render, script_qa

WORKFLOW = "video_short"


def spec() -> dict:
    return json.loads(Path(os.environ.get("AICO_VIDEO_SPEC", ROOT / "businesses" / "video" / "spec.json")).read_text())


def _dir(env, default) -> Path:
    d = Path(os.environ.get(env, ROOT / default))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save(conn, task, kind: str, path: Path, author: str, version: int, data: bytes | None = None) -> int:
    if data is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with tx(conn):
        aid = conn.execute(
            "INSERT INTO artifacts(task_id,workflow_run_id,business_id,kind,path,sha256,author_agent,version,status,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (task["id"], task["workflow_run_id"], task["business_id"], kind, str(path), sha, author, version, "draft",
             now())).lastrowid
        audit(conn, author, "artifact_saved", f"artifact:{aid}", {"kind": kind, "sha256": sha})
    return aid


def _load(conn, artifact_id: int) -> tuple[dict, bytes]:
    a = conn.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
    data = Path(a["path"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != a["sha256"]:
        raise StepError(f"artifact {artifact_id} changed after save (integrity check failed)")
    return a, data


def start(conn, *, topic: str, pmid: str, angle: str = "", business_id=None, actor="owner") -> int:
    policy = check_running_allowed(conn)
    src = sources.load_many([pmid])[0]
    if src.get("injection_flags"):
        raise sources.QuarantinedSource(f"PMID {pmid} flagged: {src['injection_flags']}")
    key = hashlib.sha256(f"{WORKFLOW}|{topic}|{pmid}|{angle}".encode()).hexdigest()[:16]
    with tx(conn):
        r = conn.execute("SELECT id FROM workflow_runs WHERE workflow=? AND json_extract(params_json,'$.key')=?"
                         " AND status IN ('running','completed')", (WORKFLOW, key)).fetchone()
        if r:
            return r["id"]
        run_id = conn.execute(
            "INSERT INTO workflow_runs(workflow,business_id,params_json,max_revisions,budget_usd,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (WORKFLOW, business_id, json.dumps({"topic": topic, "pmid": pmid, "angle": angle, "key": key},
                                                ensure_ascii=False),
             policy["limits"]["max_revisions_per_workflow"], policy["budget"]["per_workflow_default_usd"], now(), now())
        ).lastrowid
        audit(conn, actor, "workflow_started", f"workflow_run:{run_id}", {"workflow": WORKFLOW, "pmid": pmid})
    T.create_task(conn, title=f"Video script v1: {topic}", department="video_production", step="script",
                  business_id=business_id, workflow_run_id=run_id, reviewer_department="video_qa", priority=3,
                  budget_usd=policy["budget"]["per_task_default_usd"], idempotency_key=f"wf{run_id}:script:1",
                  input={"version": 1}, actor=actor)
    return run_id


def _params(run):
    return json.loads(run["params_json"])


def _agent(conn, runner, dept, task, run, prompt):
    d = DEPARTMENTS[dept]
    ver, system = prompt_for(conn, d["agent"])
    res = run_agent(conn, runner, agent=d["agent"], system=system, prompt=prompt, tier=d["tier"],
                    task=task, run=run, prompt_version=ver)
    if res.is_error:
        raise StepError(f"{d['agent']} failed: {res.error}")
    return res


# ---------------------------------------------------------------- steps
def step_script(conn, runner, task, run):
    p = _params(run)
    inp = json.loads(task["input_json"] or "{}")
    src = sources.load_many([p["pmid"]])
    prompt = (f"Topic: {p['topic']}\nAngle: {p.get('angle', '')}\n\nSOURCE:\n{sources.render_for_agent(src)}\n")
    if inp.get("feedback"):
        _, prev = _load(conn, inp["prev_script_id"])
        prompt += (f"\nPREVIOUS SCRIPT:\n{prev.decode()}\n\nREVIEWER FEEDBACK TO FIX:\n"
                   f"{json.dumps(inp['feedback'], ensure_ascii=False, indent=1)}\n")
    prompt += "\nReturn the JSON script now."
    script = extract_json(_agent(conn, runner, "video_production", task, run, prompt).text)
    v = inp.get("version", 1)
    path = _dir("AICO_ARTIFACTS", "data/artifacts") / f"video_run{run['id']}" / f"t{task['id']}_v{v}_script.json"
    aid = _save(conn, task, "video_script", path, "video_writer", v,
                json.dumps(script, ensure_ascii=False, indent=1).encode())
    return {"script_artifact_id": aid, "version": v}


def step_script_review(conn, runner, task, run):
    policy = check_running_allowed(conn)
    inp = json.loads(task["input_json"])
    art, data = _load(conn, inp["script_artifact_id"])
    script = json.loads(data)
    src = sources.load_many([_params(run)["pmid"]])
    det = script_qa.check_script(script, src, spec())
    esc = data.decode().replace("</script_under_review", "&lt;/script_under_review")
    llm = extract_json(_agent(conn, runner, "video_qa", task, run,
                              f"ORIGINAL SOURCE:\n{sources.render_for_agent(src)}\n\n"
                              f"<script_under_review>\n{esc}\n</script_under_review>\nReturn the JSON review now.").text)
    score = float(llm.get("score", 0))
    fe = int(llm.get("factual_errors", 0) or 0)
    llm_ok = score >= policy["quality"]["min_llm_review_score"] and fe == 0
    ok = det["pass"] and llm_ok
    with tx(conn):
        for who, method, verdict, sc, body in (("video_script_checks", "deterministic", det["pass"], None, det),
                                               ("video_reviewer", "llm", llm_ok, score, llm)):
            conn.execute("INSERT INTO reviews(artifact_id,reviewer_agent,method,verdict,score,checks_json,created_at)"
                         " VALUES (?,?,?,?,?,?,?)", (art["id"], who, method, "pass" if verdict else "fail", sc,
                                                     json.dumps(body, ensure_ascii=False), now()))
        conn.execute("UPDATE artifacts SET status=? WHERE id=?", ("in_review" if ok else "rejected", art["id"]))
    feedback = [c for c in det["checks"] if not c["pass"]] + llm.get("issues", [])
    return {"pass": ok, "script_artifact_id": art["id"], "version": art["version"], "score": score,
            "factual_errors": fe, "feedback": feedback}


def step_render(conn, runner, task, run):
    inp = json.loads(task["input_json"])
    art, data = _load(conn, inp["script_artifact_id"])
    script = json.loads(data)
    src = sources.load_many([_params(run)["pmid"]])
    base = _dir("AICO_ARTIFACTS", "data/artifacts") / f"video_run{run['id']}"
    out = base / f"t{task['id']}_v{art['version']}.mp4"
    res = render.render(script, src, spec(), out, base / f"t{task['id']}_frames", palette_idx=run["id"])
    vid = _save(conn, task, "video", out, "renderer", art["version"])
    return {"video_artifact_id": vid, "script_artifact_id": art["id"], "planned_seconds": res["planned_seconds"],
            "scene_seconds": [float(s["seconds"]) for s in script["scenes"]]}


def step_media_qa(conn, runner, task, run):
    inp = json.loads(task["input_json"])
    art, _ = _load(conn, inp["video_artifact_id"])
    res = media_qa.check_media(Path(art["path"]), spec(), inp["planned_seconds"])
    t, times = 0.0, []
    for s in inp["scene_seconds"] + [4.0]:
        times.append(t + s / 2); t += s
    sheet = media_qa.contact_sheet(Path(art["path"]), Path(art["path"]).with_suffix(".sheet.png"), times)
    with tx(conn):
        conn.execute("INSERT INTO reviews(artifact_id,reviewer_agent,method,verdict,score,checks_json,created_at)"
                     " VALUES (?,?,?,?,?,?,?)", (art["id"], "media_checks", "deterministic",
                                                 "pass" if res["pass"] else "fail", None,
                                                 json.dumps(res, ensure_ascii=False), now()))
    if not res["pass"]:
        raise StepError(f"media QA failed: {[c for c in res['checks'] if not c['pass']]}")
    return {**inp, "contact_sheet": str(sheet), "duration": res["duration"], "size": res["size"]}


def step_package(conn, runner, task, run):
    inp = json.loads(task["input_json"])
    vart, _ = _load(conn, inp["video_artifact_id"])
    sart, sdata = _load(conn, inp["script_artifact_id"])
    gates = {r["reviewer_agent"]: r["verdict"] for r in conn.execute(
        "SELECT reviewer_agent, verdict FROM reviews WHERE artifact_id IN (?,?) ORDER BY id", (vart["id"], sart["id"]))}
    need = {"video_script_checks", "video_reviewer", "media_checks"}
    if not need <= set(gates) or any(gates[k] != "pass" for k in need):
        raise StepError(f"not all gates passed: {gates}")
    authorize_action(conn, "write_outbox", {"artifact_id": vart["id"]}, "ceo")
    dest = _dir("AICO_MEDIA", "media") / f"video_run{run['id']}"
    dest.mkdir(parents=True, exist_ok=True)
    mp4 = dest / f"video_run{run['id']}_v{vart['version']}.mp4"
    shutil.copyfile(vart["path"], mp4)
    shutil.copyfile(inp["contact_sheet"], dest / "contact_sheet.png")
    script = json.loads(sdata)
    (dest / "script.json").write_bytes(sdata)
    (dest / "README.md").write_text(
        f"# {script['title']}\n\nSTATUS: 未公開・オーナー確認待ち (approval pending)\n\n"
        f"- video sha256: `{vart['sha256']}`\n- duration: {inp['duration']:.1f}s, size: {inp['size']} bytes\n"
        f"- source PMID: {_params(run)['pmid']}\n- QA: deterministic script checks, independent LLM review, media checks = pass\n\n"
        "## 字幕\n" + "\n".join(f"{i + 1}. ({s['seconds']}s) {s['text']}" for i, s in enumerate(script["scenes"]))
        + f"\n\n## 注意\n{script['caveat']}\n")
    with tx(conn):
        conn.execute("UPDATE artifacts SET status='ready_for_owner' WHERE id=?", (vart["id"],))
    appr = request_approval(conn, "publish_external", {"artifact_id": vart["id"], "sha256": vart["sha256"],
                                                       "platforms": spec()["target_platforms"]},
                            "ceo", task_id=task["id"], artifact_id=vart["id"],
                            reason="Video passed script checks, independent review and media checks. Owner must watch "
                                   "it and check it against the paper before any upload.")
    return {"media_dir": str(dest), "approval_id": appr, "video_artifact_id": vart["id"]}


HANDLERS = {"script": step_script, "script_review": step_script_review, "render": step_render,
            "media_qa": step_media_qa, "package": step_package}


def advance(conn, task_id: int, out: dict, actor="ceo") -> None:
    t = T.get(conn, task_id)
    run = conn.execute("SELECT * FROM workflow_runs WHERE id=?", (t["workflow_run_id"],)).fetchone()
    policy = check_running_allowed(conn)
    common = dict(business_id=t["business_id"], workflow_run_id=run["id"],
                  budget_usd=policy["budget"]["per_task_default_usd"], depends_on=[task_id], actor=actor)
    rid, step = run["id"], t["step"]
    if step == "script":
        T.create_task(conn, title=f"Script review v{out['version']}", department="video_qa", step="script_review",
                      priority=2, idempotency_key=f"wf{rid}:script_review:{out['version']}", input=out, **common)
    elif step == "script_review":
        if out["pass"]:
            T.create_task(conn, title=f"Render v{out['version']}", department="engineering", step="render", priority=2,
                          idempotency_key=f"wf{rid}:render:{out['version']}", input=out, **common)
        else:
            nv = out["version"] + 1
            key = f"wf{rid}:script:{nv}"
            if run["revisions"] >= run["max_revisions"] and not conn.execute(
                    "SELECT 1 FROM tasks WHERE idempotency_key=?", (key,)).fetchone():
                _finish(conn, rid, "failed", f"script quality not met after {run['revisions']} revisions; nothing rendered")
                return
            with tx(conn):
                if not conn.execute("SELECT 1 FROM tasks WHERE idempotency_key=?", (key,)).fetchone():
                    conn.execute("UPDATE workflow_runs SET revisions=revisions+1, updated_at=? WHERE id=?", (now(), rid))
            T.create_task(conn, title=f"Revise script v{nv}", department="video_production", step="script", priority=3,
                          idempotency_key=key, input={"version": nv, "feedback": out["feedback"],
                                                      "prev_script_id": out["script_artifact_id"]}, **common)
    elif step == "render":
        T.create_task(conn, title="Media QA", department="quality_assurance", step="media_qa", priority=2,
                      idempotency_key=f"wf{rid}:media_qa:{out['video_artifact_id']}", input=out, **common)
    elif step == "media_qa":
        T.create_task(conn, title="Package for owner review", department="ceo", step="package", priority=1,
                      idempotency_key=f"wf{rid}:package:{out['video_artifact_id']}", input=out, **common)
    elif step == "package":
        _finish(conn, rid, "completed", f"ready for owner review; approval #{out['approval_id']}")


def rerender(conn, run_id: int, actor="owner") -> int:
    """Re-render a completed run from its already-approved script (renderer changed; no AI cost).
    The old pending publish approval is expired; media QA and packaging run again."""
    run = conn.execute("SELECT * FROM workflow_runs WHERE id=? AND workflow=?", (run_id, WORKFLOW)).fetchone()
    if run is None or run["status"] != "completed":
        raise StepError(f"run {run_id} is not a completed {WORKFLOW} run")
    rv = conn.execute("SELECT * FROM tasks WHERE workflow_run_id=? AND step='script_review' AND status='completed'"
                      " ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    out = json.loads(rv["output_json"])
    if not out.get("pass"):
        raise StepError("latest script review did not pass")
    n = conn.execute("SELECT COUNT(*) n FROM tasks WHERE workflow_run_id=? AND step='render'", (run_id,)).fetchone()["n"]
    with tx(conn):
        conn.execute("UPDATE approvals SET status='expired', reason=COALESCE(reason,'')||' [expired: re-rendered]'"
                     " WHERE status='pending' AND artifact_id IN (SELECT id FROM artifacts WHERE workflow_run_id=?)",
                     (run_id,))
        conn.execute("UPDATE artifacts SET status='archived' WHERE workflow_run_id=? AND kind='video'", (run_id,))
        conn.execute("UPDATE workflow_runs SET status='running', result=NULL, updated_at=? WHERE id=?", (now(), run_id))
        audit(conn, actor, "video_rerender", f"workflow_run:{run_id}", {})
    return T.create_task(conn, title=f"Re-render #{n + 1}", department="engineering", step="render", priority=1,
                         business_id=run["business_id"], workflow_run_id=run_id, budget_usd=0.01,
                         idempotency_key=f"wf{run_id}:rerender:{n + 1}", input=out, actor=actor)
