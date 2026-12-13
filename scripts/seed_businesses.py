"""Seed business candidates from data/research/market_research_2026-12.md (idempotent).
Scores are the research agent's ESTIMATES (scorecard, max 30), not measurements."""
import sys; sys.path.insert(0, __import__("os").path.dirname(__file__) + "/..")
from aico.db import connect
from aico import memory

C = [
 ("science_explainer_jp", "A: 論文根拠の科学解説 (note 有料メンバーシップ)", "piloting",
  "原著論文に照合した日本語解説に、一定数の読者が月額¥500を払う",
  "無料記事6本を人間ファクトチェック後に公開できる品質で作成できること",
  "6週間でフォロワー100+ かつ 有料記事/メンバーシップの購入者が出ること",
  "6週時点でフォロワー<100、または有料3本で有料会員0、または法的苦情/削除要請1件", 24),
 ("evidence_brief_service", "C: エビデンス・ブリーフ受託 (ココナラ等)", "candidate",
  "中小事業者/発信者が5本程度の論文要約ブリーフに¥5,000-10,000を払う",
  "Aの制作パイプラインを流用でき、追加開発がほぼ不要であること",
  "6週間で受注2件以上 or 問い合わせ5件以上、実効時給¥2,000以上",
  "6週で受注<2かつ問い合わせ<5、または実効時給<¥2,000", 23),
 ("digital_templates", "B: テンプレート等デジタル商品 (BOOTH/Gumroad)", "candidate",
  "特定ニッチの実務テンプレートに需要がある", "飽和していない具体ニッチを1つ特定できること", "", "汎用テンプレート市場は飽和(要検証)", 21),
 ("micro_saas", "D: ニッチWebツール", "candidate", "特定課題の計算/チェックツールに課金/広告収益",
  "検索流入に依存しない獲得経路があること", "", "AI要約による検索クリック減の影響が大きい", 20),
 ("youtube_science", "A': 科学解説YouTube", "candidate", "動画化で到達拡大",
  "Aで需要確認後のみ", "", "YouTubeの量産/非真正コンテンツ規制(2025-07/2026-07)に抵触リスク", 18),
 ("translation_jp", "E: 英語科学記事の翻訳", "candidate", "翻訳需要", "CC BY等の権利クリア素材に限定できること", "",
  "翻訳権: 権利者許諾が原則必要", 16),
]
conn = connect()
for slug, name, status, hyp, adopt, cont, kill, score in C:
    memory.upsert_business(conn, slug=slug, name=name, status=status, hypothesis=hyp, adopt=adopt, cont=cont, kill=kill,
                           score={"scorecard_total_30": score, "epistemic": "estimate",
                                  "source": "data/research/market_research_2026-12.md"}, actor="strategist")
if not conn.execute("SELECT 1 FROM records WHERE title LIKE 'Pilot selection%'").fetchone():
    memory.add_record(conn, kind="decision", title="Pilot selection: A (science explainer) + C as cheap add-on",
        body="Scorecard A24 C23 B21 D20 A'18 E16 (estimates). Margin between A and C is small; A chosen because the "
             "production pipeline is shared and evidence of note membership growth exists. Demand for science explainers "
             "specifically: NO direct evidence found -> must be validated before any further build-out.",
        evidence=["data/research/market_research_2026-12.md"], epistemic="estimate", agent="strategist")
    memory.add_record(conn, kind="hypothesis", title="Readers will pay ¥500/month for paper-verified explainers",
        body="Unvalidated. Test: 6 free posts then paid tier.", epistemic="hypothesis", agent="strategist",
        business_id=memory.business_id(conn, "science_explainer_jp"))
    memory.add_record(conn, kind="risk", title="Health content legal risk (薬機法/景表法), YouTube inauthentic-content policy",
        body="No product names, no affiliate links, mandatory limitations + medical disclaimer; YouTube deferred.",
        evidence=["data/research/market_research_2026-12.md"], epistemic="estimate", agent="compliance")
print("seeded")
