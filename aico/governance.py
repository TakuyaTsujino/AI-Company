"""Governance: owner policy, emergency stop, approvals, audit log, redaction.

Rules enforced here are NOT modifiable by agents:
- policy.json is owner-signed (sha256 stored in DB meta). Any unsigned change
  halts all agent execution (PolicyTampered).
- Emergency stop = file data/STOP (works even if DB is locked/corrupt).
- Outward-facing actions require an approval whose payload hash matches the
  exact payload being executed, and each approval is single-use.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from .db import ROOT, now, tx

POLICY_PATH = Path(os.environ.get("AICO_POLICY", ROOT / "config" / "policy.json"))


def data_dir() -> Path:
    d = Path(os.environ.get("AICO_DATA", ROOT / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def stop_file() -> Path:
    return data_dir() / "STOP"


def repo_stop_file() -> Path:
    """Git-tracked stop flag. The owner can create it from the GitHub mobile app
    ("Add file" -> control/STOP) and every later cycle (which pulls first) halts."""
    return Path(os.environ.get("AICO_CONTROL", ROOT / "control")) / "STOP"


class GovernanceError(Exception):
    pass


class EmergencyStop(GovernanceError):
    pass


class PolicyTampered(GovernanceError):
    pass


class ApprovalRequired(GovernanceError):
    pass


class BudgetExceeded(GovernanceError):
    pass


# ---------------------------------------------------------------- redaction
_SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[abpr]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"(?i)(api[_-]?key|password|secret|token)\s*[:=]\s*['\"]?[^\s'\"]{8,}"),
]


def redact(text: str) -> str:
    if not text:
        return text
    for p in _SECRET_PATTERNS:
        text = p.sub("[REDACTED]", text)
    return text


# ---------------------------------------------------------------- audit log
def audit(conn, actor: str, action: str, target: str = "", detail: dict | None = None) -> None:
    """Append-only, hash-chained audit entry (tamper-evident)."""
    detail_s = redact(json.dumps(detail or {}, ensure_ascii=False, sort_keys=True))
    row = conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else "GENESIS"
    ts = now()
    h = hashlib.sha256(f"{prev}|{ts}|{actor}|{action}|{target}|{detail_s}".encode()).hexdigest()
    conn.execute(
        "INSERT INTO audit_log(ts,actor,action,target,detail_json,prev_hash,hash) VALUES (?,?,?,?,?,?,?)",
        (ts, actor, action, target, detail_s, prev, h),
    )


def verify_audit_chain(conn) -> tuple[bool, int | None]:
    prev = "GENESIS"
    for r in conn.execute("SELECT * FROM audit_log ORDER BY id"):
        h = hashlib.sha256(
            f"{prev}|{r['ts']}|{r['actor']}|{r['action']}|{r['target']}|{r['detail_json']}".encode()
        ).hexdigest()
        if r["prev_hash"] != prev or r["hash"] != h:
            return False, r["id"]
        prev = r["hash"]
    return True, None


# ---------------------------------------------------------------- policy
def _policy_bytes() -> bytes:
    return POLICY_PATH.read_bytes()


def policy_hash() -> str:
    return hashlib.sha256(_policy_bytes()).hexdigest()


def sign_policy(conn, actor: str = "owner") -> str:
    h = policy_hash()
    with tx(conn):
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('policy_sha256',?)", (h,))
        audit(conn, actor, "policy_signed", str(POLICY_PATH), {"sha256": h})
    return h


def load_policy(conn) -> dict:
    """Return policy; raise PolicyTampered if it changed without owner signature."""
    h = policy_hash()
    row = conn.execute("SELECT value FROM meta WHERE key='policy_sha256'").fetchone()
    if row is None:
        raise PolicyTampered("policy not signed yet: run `python -m aico policy-sign` as owner")
    if row["value"] != h:
        raise PolicyTampered("config/policy.json changed without owner signature; execution halted")
    return json.loads(_policy_bytes())


# ---------------------------------------------------------------- emergency stop
def is_stopped() -> bool:
    return stop_file().exists() or repo_stop_file().exists()


def stop_reason() -> str:
    for f in (stop_file(), repo_stop_file()):
        if f.exists():
            return f"{f}: " + (f.read_text().strip() or "(no reason given)")
    return ""


def emergency_stop(conn, actor: str, reason: str) -> None:
    stop_file().write_text(f"{now()} {actor}: {reason}\n")
    repo_stop_file().parent.mkdir(parents=True, exist_ok=True)
    repo_stop_file().write_text(f"{now()} {actor}: {reason}\n")
    try:
        with tx(conn):
            audit(conn, actor, "emergency_stop", "", {"reason": reason})
    except Exception:  # stop must succeed even if DB is unavailable
        pass


def resume(conn, actor: str) -> None:
    for f in (stop_file(), repo_stop_file()):
        if f.exists():
            f.unlink()
    with tx(conn):
        audit(conn, actor, "resume", "", {})


def check_running_allowed(conn) -> dict:
    if is_stopped():
        raise EmergencyStop(stop_reason())
    return load_policy(conn)


# ---------------------------------------------------------------- approvals
def _payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def request_approval(conn, action_type: str, payload: dict, requested_by: str,
                     task_id=None, artifact_id=None, reason: str = "") -> int:
    ph = _payload_hash(payload)
    with tx(conn):
        existing = conn.execute(
            "SELECT id FROM approvals WHERE action_type=? AND payload_sha256=? AND status='pending'",
            (action_type, ph)).fetchone()
        if existing:
            return existing["id"]
        cur = conn.execute(
            "INSERT INTO approvals(action_type,payload_json,payload_sha256,requested_by,task_id,artifact_id,reason,created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (action_type, json.dumps(payload, ensure_ascii=False), ph, requested_by, task_id, artifact_id, reason, now()))
        audit(conn, requested_by, "approval_requested", f"approval:{cur.lastrowid}", {"action_type": action_type})
        return cur.lastrowid


def decide_approval(conn, approval_id: int, approve: bool, decided_by: str, reason: str = "") -> None:
    if decided_by != "owner":
        raise GovernanceError("only the owner can decide approvals")
    with tx(conn):
        r = conn.execute("SELECT status FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if not r or r["status"] != "pending":
            raise GovernanceError(f"approval {approval_id} is not pending")
        conn.execute("UPDATE approvals SET status=?, decided_by=?, decided_at=?, reason=? WHERE id=?",
                     ("approved" if approve else "rejected", decided_by, now(), reason, approval_id))
        audit(conn, decided_by, "approval_" + ("approved" if approve else "rejected"),
              f"approval:{approval_id}", {"reason": reason})


def authorize_action(conn, action_type: str, payload: dict, actor: str) -> int | None:
    """Gate for every outward/irreversible action. Returns consumed approval id
    (or None for auto-approved internal actions). Raises ApprovalRequired."""
    policy = check_running_allowed(conn)
    appr = policy["approval"]
    if action_type in appr["auto_approved"] and action_type not in appr["always_require_owner"]:
        with tx(conn):
            audit(conn, actor, "action_auto_approved", action_type, {})
        return None
    ph = _payload_hash(payload)
    with tx(conn):
        r = conn.execute(
            "SELECT id FROM approvals WHERE action_type=? AND payload_sha256=? AND status='approved' ORDER BY id LIMIT 1",
            (action_type, ph)).fetchone()
        if not r:
            audit(conn, actor, "action_blocked_no_approval", action_type, {"payload_sha256": ph})
            raise ApprovalRequired(f"{action_type} requires owner approval (payload {ph[:12]})")
        conn.execute("UPDATE approvals SET status='consumed' WHERE id=?", (r["id"],))
        audit(conn, actor, "action_authorized", action_type, {"approval_id": r["id"]})
        return r["id"]
