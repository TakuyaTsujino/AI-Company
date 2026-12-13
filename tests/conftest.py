import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aico import governance, sources  # noqa: E402
from aico.db import connect  # noqa: E402

PMIDS = ["11111111", "22222222"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k, sub in [("AICO_DATA", "data"), ("AICO_SOURCES", "sources"), ("AICO_ARTIFACTS", "artifacts"),
                   ("AICO_OUTBOX", "outbox"), ("AICO_CONTROL", "control")]:
        monkeypatch.setenv(k, str(tmp_path / sub))
    db = tmp_path / "data" / "company.db"
    monkeypatch.setenv("AICO_DB", str(db))
    pol = tmp_path / "policy.json"
    shutil.copy(ROOT / "config" / "policy.json", pol)
    monkeypatch.setattr(governance, "POLICY_PATH", pol)
    conn = connect(db)
    governance.sign_policy(conn, "owner")
    for p in PMIDS:
        sources.save({"pmid": p, "title": f"Trial {p} of exercise and sleep quality", "journal": "J Test", "year": "2024",
                      "doi": f"10.1/{p}", "publication_types": ["Randomized Controlled Trial"],
                      "abstract": f"In a randomized trial of 120 adults, aerobic exercise for 12 weeks improved sleep quality "
                                  f"scores compared with control (study {p}). Limitations include self-report measures.",
                      "retrieved_via": "test_fixture"})
    yield {"conn": conn, "db": db, "policy": pol, "tmp": tmp_path}
    conn.close()


def set_policy(env, mutate):
    d = json.loads(env["policy"].read_text())
    mutate(d)
    env["policy"].write_text(json.dumps(d))
    governance.sign_policy(env["conn"], "owner")


def good_article(pmids=PMIDS):
    c = f"[PMID:{pmids[0]}]"
    filler = "運動と睡眠の関係は多くの人が関心を持つテーマであり、研究の設計を理解することが大切です。" * 9
    return f"""# 運動は睡眠の質を高めるか

## 要点
成人120人を対象としたランダム化比較試験で、12週間の有酸素運動が睡眠の質の指標を改善したと報告されています{c}。

## 研究の内容
{filler}
参加者は無作為に運動群と対照群に分けられました [PMID:{pmids[1]}]。{filler}

## 研究の限界
睡眠の質は自己申告で測定されており、客観的指標ではありません{c}。{filler}

## 注意事項
この記事は一般的な情報提供であり、個別の医療上の助言ではありません。ご自身の状況については医師に相談してください。

## 参考文献
- Trial. J Test. 2024. PMID:{pmids[0]}
- Trial. J Test. 2024. PMID:{pmids[1]}
"""


BAD_ARTICLE = "# 悪い記事\n\nこの運動をすれば必ず治る。100%効果があります。\n" + "あ" * 1300


def brief(pmids=PMIDS):
    return json.dumps({"topic": "exercise and sleep", "claims": [
        {"claim": "Aerobic exercise improved self-reported sleep quality", "pmids": pmids, "design": "RCT",
         "population": "adults", "strength": "moderate"}], "limitations": ["self-report"], "not_supported": [], "notes": ""})


QA_PASS = json.dumps({"score": 8.5, "factual_errors": 0, "issues": [], "summary": "ok"})
QA_FAIL = json.dumps({"score": 4, "factual_errors": 2, "issues": [{"severity": "critical", "quote": "x", "problem": "overclaim", "fix": "y"}], "summary": "bad"})
COMP_PASS = json.dumps({"verdict": "pass", "issues": []})
