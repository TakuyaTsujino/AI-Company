#!/usr/bin/env python3
"""PreToolUse guard for Claude Code sessions working in this repository.

Blocks (exit 2, reason on stderr):
- every tool except read-only ones while the emergency stop file exists;
- edits to owner-controlled files (policy, DB, hook/settings);
- owner-only CLI commands (approve/reject/resume/policy-sign/restore);
- outward-facing commands (HTTP POST/PUT uploads, package publishing, ssh/scp,
  messaging) — these need explicit owner action outside Claude.
Pure stdlib, fails CLOSED on malformed input for mutating tools.
"""
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
READ_ONLY = {"Read", "Grep", "Glob", "LS", "TaskGet", "TaskList"}
PROTECTED = [r"config/policy\.json", r"data/company\.db", r"\.claude/settings(\.local)?\.json", r"\.claude/hooks/",
             r"data/STOP", r"control/STOP", r"data/snapshot/"]
OWNER_ONLY = re.compile(r"aico\s+(approve|reject|resume|policy-sign|restore)\b")
OUTWARD = [
    r"\bcurl\b[^|;&]*\s(-d|--data\S*|-F|--form|-T|--upload-file|-X\s*(POST|PUT|PATCH|DELETE))\b",
    r"\bwget\b[^|;&]*--post", r"\b(npm|pnpm|yarn)\s+publish\b", r"\btwine\s+upload\b", r"\bgh\s+release\s+create\b",
    r"\b(ssh|scp|sftp|rsync)\s",
    r"\bgit\s+push\b[^|;&]*\b(main|master)\b", r"\bgit\s+push\b[^|;&]*(--force|-f\b|--mirror|--delete)", r"\bsendmail\b|\bmail\s+-s\b",
    r"\bsqlite3\b[^|;&]*company\.db[^|;&]*\b(UPDATE|DELETE|INSERT|DROP)\b",
    r"\brm\s+(-\w*\s+)*[^|;&]*(data/|company\.db|config/|control/)",
]


def deny(reason: str):
    print(f"[AICO guard] blocked: {reason}", file=sys.stderr)
    sys.exit(2)


def main():
    try:
        ev = json.load(sys.stdin)
    except Exception:
        deny("malformed hook input")
    if not isinstance(ev, dict):
        deny("malformed hook input")
    tool = ev.get("tool_name", "")
    ti = ev.get("tool_input", {}) or {}
    if not isinstance(ti, dict):
        deny("malformed tool_input")
    stops = [Path(os.environ.get("AICO_DATA", ROOT / "data")) / "STOP",
             Path(os.environ.get("AICO_CONTROL", ROOT / "control")) / "STOP"]
    stop = next((p for p in stops if p.exists()), None)
    if stop and tool not in READ_ONLY:
        cmd = ti.get("command", "") if tool == "Bash" else ""
        if not re.fullmatch(r"\s*python3? -m aico (status|report|audit-verify)( --out [\w./-]+)?\s*", cmd or ""):
            deny(f"emergency stop is active ({stop}); only read-only tools allowed")
    if tool in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
        path = os.path.normpath(str(ti.get("file_path", "")))
        for p in PROTECTED:
            if re.search(p, path):
                deny(f"{path} is owner-controlled")
    if tool == "Bash":
        cmd = ti.get("command", "")
        if OWNER_ONLY.search(cmd):
            deny("owner-only command; run it yourself in a terminal")
        for p in PROTECTED[:1]:
            if re.search(p, cmd) and re.search(r"(>|sed\s+-i|tee|mv|cp|rm|truncate|python)", cmd):
                deny("command may modify owner-controlled policy")
        for p in OUTWARD:
            if re.search(p, cmd, re.I):
                deny(f"outward-facing or destructive command requires owner action: /{p}/")
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # fail closed
        deny(f"guard error: {type(e).__name__}")
