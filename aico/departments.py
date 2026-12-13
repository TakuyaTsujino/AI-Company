"""Department registry. Prompts live in prompts/<agent>.md (version v1);
improved versions are stored in prompt_versions and only become active after
measured A/B improvement (see improve.py)."""
from __future__ import annotations

from .db import ROOT

DEPARTMENTS = {
    "ceo":        {"agent": "ceo",        "tier": "critical", "llm": False},  # deterministic orchestrator
    "strategy":   {"agent": "strategist", "tier": "standard", "llm": True},
    "market_research": {"agent": "market_researcher", "tier": "standard", "llm": True},
    "r_and_d":    {"agent": "researcher", "tier": "standard", "llm": True},
    "production": {"agent": "writer",     "tier": "standard", "llm": True},
    "marketing":  {"agent": "marketer",   "tier": "routine",  "llm": True},
    "finance":    {"agent": "finance",    "tier": "routine",  "llm": False},  # pure code
    "quality_assurance": {"agent": "qa_reviewer", "tier": "standard", "llm": True},
    "legal":      {"agent": "compliance", "tier": "routine",  "llm": True},
    "engineering": {"agent": "ops",       "tier": "routine",  "llm": False},  # pure code
    # Video division (第1事業部). Reviewer uses a different, stronger model than the writer
    # so that their errors are less correlated.
    "video_production": {"agent": "video_writer",  "tier": "standard", "llm": True},
    "video_qa":         {"agent": "video_reviewer", "tier": "critical", "llm": True},
}


def prompt_for(conn, agent: str) -> tuple[str, str]:
    """Return (version, body) of the active prompt for agent."""
    r = conn.execute("SELECT version, body FROM prompt_versions WHERE agent=? AND status='active'"
                     " ORDER BY id DESC LIMIT 1", (agent,)).fetchone()
    if r:
        return r["version"], r["body"]
    return "v1", (ROOT / "prompts" / f"{agent}.md").read_text()
