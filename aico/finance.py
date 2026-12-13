"""Financial management: ledger, budgets, P&L.

Ledger statuses
- metered   : measured by our own system (e.g. claude CLI total_cost_usd; note:
              this is the CLI's list-price estimate, actual billing depends on plan)
- verified  : confirmed against an external statement (owner-entered with source)
- unverified: claimed but not confirmed (e.g. a sale seen in a screenshot)
- estimate  : forecast / assumption. NEVER counted as actuals.
Revenue counts as actual ONLY when status == 'verified'.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .db import now, tx
from .governance import BudgetExceeded, audit

COST_CATS = ("api_cost", "infra_cost", "production_cost", "advertising_cost", "transaction_fee", "refund")
ACTUAL_COST_STATUSES = ("metered", "verified", "unverified")  # costs are counted conservatively


def record(conn, *, category: str, amount_usd: float = 0.0, status: str, source: str, business_id=None,
           task_id=None, hours: float = 0.0, note: str = "", occurred_at: str | None = None, actor="system") -> int:
    if category == "revenue" and status == "metered":
        raise ValueError("revenue cannot be 'metered'; use verified/unverified/estimate")
    if amount_usd < 0:
        raise ValueError("amounts are positive; category determines sign")
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO ledger(business_id,task_id,category,amount_usd,hours,status,source,note,occurred_at,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (business_id, task_id, category, amount_usd, hours, status, source, note, occurred_at or now(), now()))
        audit(conn, actor, "ledger_entry", f"ledger:{cur.lastrowid}",
              {"category": category, "amount": amount_usd, "status": status})
    return cur.lastrowid


def _sum(conn, where: str, args=()) -> float:
    return conn.execute(f"SELECT COALESCE(SUM(amount_usd),0) v FROM ledger WHERE {where}", args).fetchone()["v"]


def ai_spend_since(conn, since_iso: str) -> float:
    return _sum(conn, "category='api_cost' AND status IN ('metered','verified') AND occurred_at >= ?", (since_iso,))


def month_start() -> str:
    d = datetime.now(timezone.utc)
    return d.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def day_start() -> str:
    d = datetime.now(timezone.utc)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def check_budget(conn, policy: dict, planned_usd: float, task=None, run=None) -> None:
    """Raise BudgetExceeded if spending planned_usd would break any cap."""
    b = policy["budget"]
    m = ai_spend_since(conn, month_start())
    d = ai_spend_since(conn, day_start())
    if m + planned_usd > b["monthly_ai_usd"]:
        raise BudgetExceeded(f"monthly AI budget: spent {m:.4f} + planned {planned_usd:.4f} > {b['monthly_ai_usd']}")
    if d + planned_usd > b["daily_ai_usd"]:
        raise BudgetExceeded(f"daily AI budget: spent {d:.4f} + planned {planned_usd:.4f} > {b['daily_ai_usd']}")
    if task is not None and task["spent_usd"] + planned_usd > task["budget_usd"]:
        raise BudgetExceeded(f"task {task['id']} budget {task['budget_usd']} would be exceeded")
    if run is not None and run["spent_usd"] + planned_usd > run["budget_usd"]:
        raise BudgetExceeded(f"workflow run {run['id']} budget {run['budget_usd']} would be exceeded")


def pnl(conn, business_id=None) -> dict:
    """Profit & loss. Revenue = verified only. Unverified/estimates shown separately."""
    w = "1=1" if business_id is None else "business_id=?"
    a = () if business_id is None else (business_id,)

    def s(extra, args=()):
        return _sum(conn, f"{w} AND {extra}", a + tuple(args))

    rev_verified = s("category='revenue' AND status='verified'")
    rev_unverified = s("category='revenue' AND status='unverified'")
    rev_estimate = s("category='revenue' AND status='estimate'")
    costs = {c: s("category=? AND status IN ('metered','verified','unverified')", (c,)) for c in COST_CATS}
    variable = costs["api_cost"] + costs["production_cost"] + costs["transaction_fee"] + costs["refund"]
    total_cost = sum(costs.values())
    hours = conn.execute(f"SELECT COALESCE(SUM(hours),0) h FROM ledger WHERE {w} AND category='human_time'", a).fetchone()["h"]
    incr = costs["advertising_cost"] + costs["production_cost"] + costs["api_cost"]
    return {
        "revenue_verified": rev_verified,
        "revenue_unverified": rev_unverified,
        "revenue_estimate_not_counted": rev_estimate,
        "costs": costs,
        "total_cost": total_cost,
        "contribution_margin": rev_verified - variable,
        "net_cash_flow": rev_verified - total_cost,
        "return_on_incremental_spend": (rev_verified / incr) if incr > 0 else None,
        "human_hours": hours,
        "revenue_data_status": "available" if conn.execute(
            f"SELECT 1 FROM ledger WHERE {w} AND category='revenue' AND status='verified' LIMIT 1", a).fetchone()
            else "not_obtained",
    }
