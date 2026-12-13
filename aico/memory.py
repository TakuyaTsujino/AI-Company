"""Corporate memory: typed records, businesses, KPIs. Every write is audited."""
from __future__ import annotations

import json

from .db import EPISTEMIC, now, tx
from .governance import audit


def add_record(conn, *, kind: str, title: str, agent: str, epistemic: str, body: str = "",
               evidence: list | dict | None = None, business_id=None, task_id=None,
               verification: str = "unverified") -> int:
    if epistemic not in EPISTEMIC:
        raise ValueError(f"epistemic must be one of {EPISTEMIC}")
    if epistemic == "measured" and not evidence:
        raise ValueError("a 'measured' record must carry evidence (source of measurement)")
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO records(kind,business_id,task_id,title,body,evidence_json,epistemic,verification,agent,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (kind, business_id, task_id, title, body, json.dumps(evidence or [], ensure_ascii=False),
             epistemic, verification, agent, now()))
        audit(conn, agent, "record_added", f"record:{cur.lastrowid}", {"kind": kind, "epistemic": epistemic})
    return cur.lastrowid


def search(conn, kind=None, business_id=None, text=None, limit=50):
    q, a = "SELECT * FROM records WHERE 1=1", []
    if kind:
        q += " AND kind=?"; a.append(kind)
    if business_id:
        q += " AND business_id=?"; a.append(business_id)
    if text:
        q += " AND (title LIKE ? OR body LIKE ?)"; a += [f"%{text}%"] * 2
    return conn.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit)).fetchall()


def upsert_business(conn, *, slug: str, name: str, status: str = "candidate", hypothesis: str = "",
                    adopt: str = "", cont: str = "", kill: str = "", score: dict | None = None,
                    actor: str = "owner") -> int:
    with tx(conn):
        r = conn.execute("SELECT id FROM businesses WHERE slug=?", (slug,)).fetchone()
        ts = now()
        if r:
            conn.execute("""UPDATE businesses SET name=?,status=?,hypothesis=?,adopt_criteria=?,continue_criteria=?,
                            kill_criteria=?,score_json=?,updated_at=? WHERE id=?""",
                         (name, status, hypothesis, adopt, cont, kill, json.dumps(score or {}, ensure_ascii=False), ts, r["id"]))
            bid = r["id"]
        else:
            bid = conn.execute("""INSERT INTO businesses(slug,name,status,hypothesis,adopt_criteria,continue_criteria,
                                  kill_criteria,score_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                               (slug, name, status, hypothesis, adopt, cont, kill,
                                json.dumps(score or {}, ensure_ascii=False), ts, ts)).lastrowid
        audit(conn, actor, "business_upserted", f"business:{bid}", {"slug": slug, "status": status})
    return bid


def business_id(conn, slug: str):
    r = conn.execute("SELECT id FROM businesses WHERE slug=?", (slug,)).fetchone()
    return r["id"] if r else None


def record_kpi(conn, *, name: str, value: float, epistemic: str, source: str, business_id=None, unit="") -> int:
    if epistemic not in EPISTEMIC:
        raise ValueError(epistemic)
    with tx(conn):
        return conn.execute(
            "INSERT INTO kpis(business_id,name,value,unit,epistemic,source,measured_at) VALUES (?,?,?,?,?,?,?)",
            (business_id, name, value, unit, epistemic, source, now())).lastrowid
