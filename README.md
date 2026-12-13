# AI-Company (AICO)

持続可能な利益と蓄積される事業資産を目的とした、最小構成の「AI企業運営システム」。
Python標準ライブラリ＋SQLiteのみ。エージェントは `claude -p` の独立プロセス（ツールなし）として起動されます。

- 部署と権限: [docs/ORG_CHARTER.md](docs/ORG_CHARTER.md)
- 運用手順（起動・停止・承認・復旧・定期実行）: [docs/OPERATIONS.md](docs/OPERATIONS.md)
- 検証結果（Mock と実サービスを区別）: [docs/VERIFICATION.md](docs/VERIFICATION.md)
- 市場調査: [data/research/market_research_2026-12.md](data/research/market_research_2026-12.md)

## 構成
```
aico/db.py          永続メモリ（SQLite, WAL）: 事業/記録/タスク/成果物/レビュー/台帳/承認/KPI/改善/監査ログ
aico/tasks.py       タスク状態機械, 原子的クレーム+リース, クラッシュ復旧, 冪等キー
aico/governance.py  署名付きポリシー, 緊急停止, 単回使用のオーナー承認, ハッシュ連鎖監査ログ, 秘密情報マスク
aico/runtime.py     エージェント実行（claude -p --tools "" / MockRunner）, 予算予約, コスト計測
aico/workflow.py    科学コンテンツ・パイロット: research→draft→qa→compliance→package（公開はしない）
aico/qa.py          決定的品質チェック（引用実在, 必須節, 禁止表現, 逐語一致率, 数値の出典, 免責）
aico/finance.py     台帳と P&L（確認済み売上のみ計上）
aico/improve.py     実測ベースの改善提案と A/B 採否（ポリシー類は対象外）
aico/dashboard.py   ローカルダッシュボード（実DBのみ表示, トークン付き承認/停止）
aico/snapshot.py    JSONL スナップショット（使い捨てコンテナ間の記憶の持ち越し）
.claude/hooks/guard.py  Claude Code 用ガード（オーナー専用操作・ポリシー改変・外部送信・STOP中の操作を拒否）
```

## クイックスタート
```bash
python -m aico import-snapshot      # 新しい環境で記憶を復元（空DBのみ）
python -m aico policy-sign          # オーナーがポリシーを確認して署名
python -m aico status
python -m aico tick --until-idle
python -m aico dashboard
python -m aico stop --reason "…"    # 緊急停止
python -m pytest -q tests           # 受入テスト（Mock）
```
