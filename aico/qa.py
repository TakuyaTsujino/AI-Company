"""Deterministic quality checks (objective, not AI opinion).

These run BEFORE and independently of any LLM reviewer. An artifact can only
pass QA if every deterministic check passes AND the independent reviewer
agent's score is >= policy threshold.
"""
from __future__ import annotations

import re

CITE_RE = re.compile(r"\[PMID:\s*(\d{5,9})\]")


def _ngrams(text: str, n: int = 12) -> set[str]:
    t = re.sub(r"\s+", " ", text.lower())
    return {t[i:i + n] for i in range(0, max(len(t) - n + 1, 0))}


def verbatim_overlap(article: str, sources: list[dict], n: int = 40) -> float:
    """Share of article character 40-grams copied verbatim from source abstracts
    (copyright guard: explanations must be in our own words)."""
    a = _ngrams(article, n)
    if not a:
        return 0.0
    src = set()
    for s in sources:
        src |= _ngrams(s.get("abstract", ""), n)
    return len(a & src) / len(a)


def check_article(article: str, sources: list[dict], policy: dict) -> dict:
    q = policy["quality"]
    allowed = {str(s["pmid"]) for s in sources}
    cited = set(CITE_RE.findall(article))
    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    add("has_citations", len(cited) > 0, f"cited={sorted(cited)}")
    unknown = cited - allowed
    add("citations_exist_in_source_store", not unknown, f"unknown PMIDs={sorted(unknown)}")
    missing_sections = [s for s in q["require_sections"] if not re.search(rf"^#+\s*.*{re.escape(s)}", article, re.M)]
    add("required_sections", not missing_sections, f"missing={missing_sections}")
    hits = [p for p in q["banned_phrases"] if p in article]
    add("no_banned_health_claims", not hits, f"hits={hits}")
    ov = verbatim_overlap(article, sources)
    add("verbatim_overlap_below_limit", ov <= q["max_verbatim_ngram_overlap"], f"overlap={ov:.3f}")
    add("length_bounds", 1200 <= len(article) <= 12000, f"chars={len(article)}")
    # Every body paragraph containing a number/percentage should carry a citation.
    uncited_numeric = []
    for para in re.split(r"\n\s*\n", article):
        if para.lstrip().startswith("#") or "参考文献" in para:
            continue
        if re.search(r"\d+(\.\d+)?\s*(%|％|倍|人|名|週|か月|ヶ月|mg|kg)", para) and not CITE_RE.search(para):
            uncited_numeric.append(para[:60])
    add("numeric_claims_cited", not uncited_numeric, f"uncited={uncited_numeric[:3]}")
    sec = re.search(r"^##\s*注意事項\s*$(.*?)(?=^##\s|\Z)", article, re.M | re.S)
    sec_text = sec.group(1) if sec else ""
    general = re.search(r"一般的な情報|情報提供|情報の提供", sec_text)
    not_advice = re.search(r"(医療|医学|医学的|個別).{0,12}(助言|アドバイス).{0,80}?(ではありません|ではない|に代わる|ものではありません)", sec_text, re.S)
    consult = re.search(r"(医師|医療機関|専門家|主治医).{0,15}(相談|受診)", sec_text, re.S)
    add("medical_disclaimer", bool(general and not_advice and consult),
        "注意事項 must state: (1) general information, (2) not individual medical advice, (3) consult a physician. "
        f"found general={bool(general)} not_advice={bool(not_advice)} consult={bool(consult)}")
    passed = all(c["pass"] for c in checks)
    return {"pass": passed, "checks": checks}
