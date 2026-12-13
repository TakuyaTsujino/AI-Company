"""Owner approvals from a phone via GitHub, without a terminal.

The owner creates a file on the DEFAULT branch (main) with the GitHub app or website:
    control/approvals/<approval_id>.approve   (content: first 12+ hex chars of the payload sha256)
    control/approvals/<approval_id>.reject    (content: optional reason)
`sync()` reads origin/main and applies matching decisions.

Trust model (stated plainly): in this cloud setup Claude's GitHub token is the owner's own
account, so GitHub cannot cryptographically tell the two apart. Separation relies on
(1) Claude only pushing to claude/* branches (harness rule + guard hook blocks pushes to main),
(2) the hash prefix binding the decision to exact content, and (3) the audit log + git history.
For real separation, give the agent its own GitHub machine account and protect main.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .db import ROOT
from .governance import GovernanceError, decide_approval


def _git(args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120)


def read_main_files(cwd=ROOT, ref="origin/main") -> dict[str, tuple[str, str]]:
    """{filename: (content, commit_author)} under control/approvals on the default branch."""
    _git(["fetch", "-q", "origin", "main"], cwd)
    ls = _git(["ls-tree", "--name-only", f"{ref}:control/approvals"], cwd)
    out = {}
    if ls.returncode != 0:
        return out
    for name in ls.stdout.split():
        content = _git(["show", f"{ref}:control/approvals/{name}"], cwd).stdout.strip()
        author = _git(["log", "-1", "--format=%an <%h>", ref, "--", f"control/approvals/{name}"], cwd).stdout.strip()
        out[name] = (content, author)
    return out


def sync(conn, files: dict[str, tuple[str, str]] | None = None, cwd=ROOT) -> list[dict]:
    files = read_main_files(cwd) if files is None else files
    applied = []
    for name, (content, author) in files.items():
        m = re.fullmatch(r"(\d+)\.(approve|reject)", name)
        if not m:
            continue
        aid, kind = int(m.group(1)), m.group(2)
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        if row is None or row["status"] != "pending":
            continue
        ph = row["payload_sha256"]
        if kind == "approve":
            token = (content.split() or [""])[0].lower()
            # bind to content: accept the payload hash or the artifact (video) sha256, >= 12 hex chars
            art_sha = json.loads(row["payload_json"]).get("sha256", "")
            if len(token) < 12 or not (ph.startswith(token) or art_sha.startswith(token)):
                applied.append({"id": aid, "result": "ignored: hash prefix missing or mismatched"})
                continue
        try:
            decide_approval(conn, aid, kind == "approve", "owner",
                            f"via GitHub main control/approvals/{name} by {author}: {content[:200]}")
            applied.append({"id": aid, "result": kind})
        except GovernanceError as e:
            applied.append({"id": aid, "result": f"error: {e}"})
    return applied
