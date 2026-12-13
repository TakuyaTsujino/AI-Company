"""Performance analytics import (measured data only) and per-video summaries.

The owner exports a CSV from the platform (e.g. YouTube Studio / TikTok analytics)
and imports it. Expected columns (header names are matched case-insensitively):
  video_run_id, platform, date, views, likes, comments, shares, saves, followers_gained, watch_time_seconds
Unknown columns are ignored; missing metrics are simply not recorded.
"""
from __future__ import annotations

import csv
from pathlib import Path

from .db import tx
from .governance import audit
from .memory import record_kpi

METRICS = ["views", "likes", "comments", "shares", "saves", "followers_gained", "watch_time_seconds"]


def import_csv(conn, path: Path, source_label: str, business_id=None) -> int:
    n = 0
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            run_id = row.get("video_run_id")
            if not run_id:
                continue
            for m in METRICS:
                if row.get(m, "") == "":
                    continue
                record_kpi(conn, name=f"video_run{run_id}:{row.get('platform', 'unknown')}:{m}",
                           value=float(row[m].replace(",", "")), unit=m, epistemic="measured",
                           source=f"{source_label} {row.get('date', '')}".strip(), business_id=business_id)
                n += 1
    with tx(conn):
        audit(conn, "owner", "analytics_imported", str(path), {"rows": n, "source": source_label})
    return n


def summary(conn) -> list[dict]:
    rows = conn.execute("SELECT name, value, measured_at FROM kpis WHERE name LIKE 'video_run%' ORDER BY id").fetchall()
    latest = {}
    for r in rows:  # latest value per metric name
        latest[r["name"]] = r["value"]
    out = {}
    for name, v in latest.items():
        run, platform, metric = name.split(":")
        out.setdefault((run, platform), {"video": run, "platform": platform})[metric] = v
    res = list(out.values())
    for d in res:
        if d.get("views"):
            d["engagement_rate"] = round((d.get("likes", 0) + d.get("comments", 0) + d.get("shares", 0)
                                          + d.get("saves", 0)) / d["views"], 4)
    return res
