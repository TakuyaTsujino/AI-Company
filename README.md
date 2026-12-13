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

## 第1事業部: 科学ショート動画（`aico/video/`）
脚本（sonnet, ツールなし）→ 決定的チェック（数値を原著要旨と照合、読み速度、禁止表現、免責）＋独立査読（opus）
→ 描画（PIL+ffmpeg, $0）→ 機械検査（ffprobe, 黒画面検出, 確認用サムネイル一覧）→ 承認待ちパッケージ。投稿機能は未実装（承認必須）。
仕様: [businesses/video/spec.json](businesses/video/spec.json)（オーナー未指定の項目は暫定と明記）。環境調査: [docs/CLOUD_ENVIRONMENT.md](docs/CLOUD_ENVIRONMENT.md)

## スマホだけでの運用（クラウド）
- 実行: Claude Code（クラウド）で `python -m aico cycle`（記憶の復元 → mainの承認ファイル反映 → 実行 → 永続化）
- 確認: 非公開のClaudeアーティファクト（レビューページ）で動画を視聴
- 承認: GitHubのmainブランチに `control/approvals/<番号>.approve`（中身はsha256の先頭16文字）を作成
- 停止: GitHubのmainブランチに `control/STOP` を作成（削除すると再開）
- 永続化: `python -m aico persist`。**リポジトリがpublicの間は拒否する**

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

## 未解決のリスク（独立レビューの指摘のうち未対応のもの）
- 承認の真正性: GitHubトークンがオーナー本人のものなので、Claudeの操作とオーナーの操作を暗号的に区別できない。対策はエージェント専用アカウントとmainの保護。
- ポリシー署名は鍵のないハッシュで、同じ権限があれば誰でも再署名できる。ガードフックは拒否リスト方式で、迂回の余地がある（`python -c` 経由など）。
- QA:
  - 記事パイプラインの数値照合は未実装（動画パイプラインのみ実装済み）
  - 日本語⇔英語の翻訳的盗用は検出できない
  - A/Bの採用基準（n=3）は統計的に不十分
- 予算チェックが原子的でない（並列実行時に1回分の上限まで超過しうる）。金額はUSDのみで、手数料・税・為替を扱っていない。
- ダッシュボードはコンテナ内の127.0.0.1にしか無く、スマホからは使えない（代わりにアーティファクトを使う）。
