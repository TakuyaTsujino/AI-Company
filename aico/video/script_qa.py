"""Deterministic checks for a short-video script (objective; run before any LLM review).

Script JSON:
{"title": str, "scenes": [{"text": str, "seconds": float, "pmid": str|null}],
 "caveat": str, "pmids": [str]}
"""
from __future__ import annotations

import re
import unicodedata

NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    return re.sub(r"\s+", "", s)


def numbers(s: str) -> set[str]:
    """Numbers in canonical form: '3,519'->'3519', '−0.30'->'0.30' -> '0.3'."""
    out = set()
    for m in NUM_RE.findall(unicodedata.normalize("NFKC", s or "")):
        v = m.replace(",", "")
        if "." in v:
            v = v.rstrip("0").rstrip(".")
        out.add(v)
    return out


def check_script(script: dict, sources: list[dict], spec: dict) -> dict:
    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    scenes = script.get("scenes") or []
    by_pmid = {str(s["pmid"]): s for s in sources}
    add("scene_count", spec["scenes"]["min"] <= len(scenes) <= spec["scenes"]["max"], f"n={len(scenes)}")
    total = sum(float(s.get("seconds") or 0) for s in scenes)
    d = spec["duration_seconds"]
    add("duration_range", d["min"] <= total <= d["max"], f"total={total:.1f}s")
    too_long = [s["text"][:20] for s in scenes if len(norm(s.get("text", ""))) > spec["max_chars_per_scene"]]
    add("chars_per_scene", not too_long, f"too_long={too_long}")
    cps = spec["reading_speed_chars_per_second"]
    rushed = [s["text"][:20] for s in scenes
              if len(norm(s.get("text", ""))) / max(float(s.get("seconds") or 0.1), 0.1) > cps]
    add("readable_speed", not rushed, f"faster than {cps} chars/s: {rushed}")
    cited = {str(s.get("pmid")) for s in scenes if s.get("pmid")} | {str(p) for p in script.get("pmids", [])}
    unknown = cited - set(by_pmid)
    add("citations_exist", not unknown and bool(cited), f"cited={sorted(cited)} unknown={sorted(unknown)}")
    # Every number shown must appear in the abstract of the PMID cited for that scene.
    bad_nums = []
    for s in scenes:
        nums = numbers(s.get("text", ""))
        if not nums:
            continue
        src = by_pmid.get(str(s.get("pmid")))
        if src is None:
            bad_nums.append((s["text"][:24], "number without citation"))
            continue
        allowed = numbers(src.get("abstract", "")) | numbers(src.get("title", "")) | numbers(str(src.get("year", "")))
        missing = nums - allowed
        if missing:
            bad_nums.append((s["text"][:24], f"not in PMID {s.get('pmid')}: {sorted(missing)}"))
    add("numbers_match_cited_source", not bad_nums, f"{bad_nums[:4]}")
    text_all = norm(script.get("title", "") + "".join(s.get("text", "") for s in scenes) + script.get("caveat", ""))
    hits = [p for p in spec["banned_phrases"] if norm(p) in text_all]
    add("no_banned_health_claims", not hits, f"hits={hits}")
    cav = norm(script.get("caveat", ""))
    add("caveat_general_info_and_consult",
        ("一般的な情報" in cav or "情報提供" in cav) and ("医師" in cav or "医療機関" in cav or "専門家" in cav),
        "caveat must say it is general information and to consult a physician")
    add("title_present", 4 <= len(norm(script.get("title", ""))) <= 40, f"title={script.get('title', '')!r}")
    return {"pass": all(c["pass"] for c in checks), "checks": checks, "total_seconds": total}
