"""Durable storage on GitHub for an ephemeral cloud container.

`persist()` exports the DB snapshot and commits business data + media to the
current branch, then pushes. It REFUSES while the repository is public:
pushing unpublished videos or business records to a public repo would be an
external publication that the owner has not approved.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from .db import ROOT, now, tx
from .governance import audit
from .snapshot import export_snapshot

PATHS = ["data/snapshot", "data/artifacts", "data/research", "media", "outbox"]


class PersistRefused(Exception):
    pass


def _run(args, **kw):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=300, **kw)


def repo_slug() -> str:
    url = _run(["git", "remote", "get-url", "origin"]).stdout.strip()
    m = re.search(r"github\.com[/:]([^/]+/[^/.]+)", url)
    if not m:
        raise PersistRefused(f"cannot parse GitHub repo from remote: {url!r}")
    return m.group(1)


def repo_is_private(slug: str | None = None) -> bool:
    r = _run(["gh", "api", f"repos/{slug or repo_slug()}", "--jq", ".private"])
    if r.returncode != 0:
        raise PersistRefused(f"cannot verify repository visibility: {r.stderr.strip()[:200]}")
    return r.stdout.strip() == "true"


def persist(conn, is_private=repo_is_private, push: bool = True, message: str = "") -> dict:
    if not is_private():
        with tx(conn):
            audit(conn, "persist", "persist_refused_public_repo", repo_slug(), {})
        raise PersistRefused("repository is PUBLIC: business data and unpublished media were not pushed. "
                             "Make the repository private first (owner action).")
    counts = export_snapshot(conn, ROOT / "data" / "snapshot")
    existing = [p for p in PATHS if (ROOT / p).exists()]
    _run(["git", "add", "-f", "--", *existing])
    if (ROOT / "control").exists():
        _run(["git", "add", "-A", "--", "control"])
    if _run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return {"committed": False, "counts": counts}
    msg = message or f"aico persist {now()}"
    r = _run(["git", "commit", "-q", "-m", msg])
    if r.returncode != 0:
        raise PersistRefused(r.stderr[-300:])
    pushed = False
    if push:
        branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
        for i in range(4):
            if _run(["git", "push", "-u", "origin", branch]).returncode == 0:
                pushed = True
                break
            time.sleep(2 ** (i + 1))
    with tx(conn):
        audit(conn, "persist", "persisted", repo_slug(), {"pushed": pushed, "counts": counts})
    return {"committed": True, "pushed": pushed, "counts": counts}
