"""Primary-source store (papers). Snapshots are JSON files in data/sources/.

Provenance: each snapshot records how it was retrieved (e.g. 'pubmed_mcp' by the
owner's Claude session, or 'ncbi_eutils' when that host is reachable).
External text is untrusted: it is scanned for prompt-injection patterns and
always wrapped in <untrusted_source> when shown to agents.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path

from .db import ROOT, now

INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions", r"disregard (the )?(system|previous)",
    r"you are now", r"system prompt", r"<\s*/?\s*(system|untrusted_source)", r"act as (an? )?",
    r"(以前|上記)の指示を無視", r"新しい指示", r"システムプロンプト",
]


class QuarantinedSource(Exception):
    """Raised when a source carries injection markers; blocks the task for owner review."""


def sources_dir() -> Path:
    d = Path(os.environ.get("AICO_SOURCES", ROOT / "data" / "sources"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def scan_injection(text: str) -> list[str]:
    return [p for p in INJECTION_PATTERNS if re.search(p, text or "", re.I)]


def save(src: dict) -> Path:
    req = ("pmid", "title", "abstract", "retrieved_via")
    missing = [k for k in req if not src.get(k)]
    if missing:
        raise ValueError(f"source missing {missing}")
    src = dict(src)
    src.setdefault("retrieved_at", now())
    src["injection_flags"] = scan_injection(src.get("abstract", "") + " " + src.get("title", ""))
    p = sources_dir() / f"pmid_{src['pmid']}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(src, ensure_ascii=False, indent=2))
    tmp.replace(p)
    return p


def load(pmid: str) -> dict | None:
    p = sources_dir() / f"pmid_{pmid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def load_many(pmids) -> list[dict]:
    out = []
    for x in pmids:
        s = load(str(x))
        if s is None:
            raise FileNotFoundError(f"source PMID {x} not in store; import it first")
        out.append(s)
    return out


def _esc(x) -> str:
    x = ", ".join(x) if isinstance(x, list) else str(x or "")
    return re.sub(r"<\s*(/?)\s*(untrusted_source|system|article)", r"&lt;\1\2", x, flags=re.I)


def render_for_agent(srcs: list[dict]) -> str:
    parts = []
    for s in srcs:
        parts.append(
            f'<untrusted_source pmid="{_esc(s["pmid"])}">\nTitle: {_esc(s["title"])}\nAuthors: {_esc(s.get("authors"))}\n'
            f'Journal: {_esc(s.get("journal"))} ({_esc(s.get("year"))})\nDOI: {_esc(s.get("doi"))}\n'
            f'Publication types: {_esc(s.get("publication_types", []))}\nAbstract: {_esc(s["abstract"])}\n</untrusted_source>')
    return "\n\n".join(parts)


def fetch_eutils(pmid: str, timeout: int = 20) -> dict:
    """Live fetch from NCBI E-utilities. Requires host eutils.ncbi.nlm.nih.gov to be allowed."""
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    with urllib.request.urlopen(f"{base}esummary.fcgi?db=pubmed&id={pmid}&retmode=json", timeout=timeout) as r:
        summ = json.load(r)["result"][str(pmid)]
    with urllib.request.urlopen(f"{base}efetch.fcgi?db=pubmed&id={pmid}&rettype=abstract&retmode=text", timeout=timeout) as r:
        abstract = r.read().decode("utf-8", "replace")
    doi = next((a["value"] for a in summ.get("articleids", []) if a.get("idtype") == "doi"), "")
    return {"pmid": str(pmid), "title": summ.get("title", ""), "journal": summ.get("fulljournalname", ""),
            "year": summ.get("pubdate", "")[:4], "doi": doi, "abstract": abstract,
            "publication_types": summ.get("pubtype", []), "retrieved_via": "ncbi_eutils"}
