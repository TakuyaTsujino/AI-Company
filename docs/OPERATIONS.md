# 運用手順 (Runbook)

前提: Python 3.10+、`claude` CLI（ログイン済み、または `ANTHROPIC_API_KEY`）。外部依存パッケージなし。

## 初回セットアップ（オーナー）
```bash
python -m aico init
# config/policy.json を読んで予算・上限を確認・修正してから署名（署名しないと全実行が停止します）
python -m aico policy-sign
python scripts/seed_businesses.py          # 事業候補と基準を登録（冪等）
# 新しいコンテナでは前回の記憶を復元:
python -m aico import-snapshot             # data/snapshot/*.jsonl → 空のDB
```

## 論文の取り込み
- ネットワークで `eutils.ncbi.nlm.nih.gov` が許可されていれば: `python -m aico fetch-source <PMID>`
- 許可されていない場合: PubMed を使えるClaudeセッションで取得したメタデータをJSON化して `python -m aico import-source file.json`
  （必須: pmid, title, abstract, retrieved_via。authors, journal, year, doi 推奨）

## 業務の実行
```bash
python -m aico start-science --topic "…" --pmids 35777076,36087457
python -m aico tick                 # 実行可能タスクを最大 max_tasks_per_tick 件処理
python -m aico tick --until-idle    # 完了まで反復
python -m aico tick --workers 2     # 並列（policy の max_parallel_agents が上限）
python -m aico status
```

## 確認・承認（オーナーのみ）
```bash
python -m aico dashboard            # http://127.0.0.1:8787/?token=… を開く（トークンなしは閲覧のみ）
python -m aico report               # data/dashboard.html に静的スナップショット
python -m aico approve <id>         # Claude からは guard フックで実行不可
python -m aico reject <id> --reason "…"
```
承認しても**自動では公開されません**。`outbox/` の原稿をオーナーが原著と照合し、手動で公開してください。

## 売上・時間の記録
```bash
python -m aico ledger-add --category revenue --amount 3.2 --status verified --source "note 振込明細 2027-01" --business science_explainer_jp
python -m aico ledger-add --category human_time --hours 0.5 --status verified --source "fact-check run2"
python -m aico kpi-add --name followers --value 42 --epistemic measured --source "note ダッシュボード 2027-01-10" --business science_explainer_jp
python -m aico pnl
```

## 停止・再開
```bash
python -m aico stop --reason "…"    # data/STOP を作成。実行中の claude プロセスも0.5秒以内に kill
python -m aico resume               # オーナーのみ
```
ダッシュボードの「全エージェント停止」ボタンでも同じ。STOP 中は Claude Code の書込/実行系ツールもフックで拒否されます。

## 異常からの復旧
- プロセスが落ちた: 次の `tick` が期限切れリースを自動回収し再実行（attempts 上限で failed）。
- ポリシー改ざん検知で停止: 変更内容を確認 → 正当なら `policy-sign`。
- DB破損: `python -m aico restore data/backups/<file>.db` または新DBに `import-snapshot`。
- 監査ログ検証: `python -m aico audit-verify`

## 永続化（クラウドコンテナは使い捨て）
作業の最後に必ず:
```bash
python -m aico backup
python -m aico export-snapshot && git add data/snapshot data/artifacts outbox && git commit -m "snapshot" && git push
```

## 定期実行
`tick` は単一インスタンス（ファイルロック）かつ冪等なので、どの仕組みからでも呼べます。
1. 推奨（安定）: 自分のPCの cron / launchd で `python -m aico tick && python -m aico export-snapshot`
2. GitHub Actions + `anthropics/claude-code-action` / `claude -p`: `ANTHROPIC_API_KEY`（API従量課金）が必要。雛形 `docs/github-actions-tick.yml.example`（未有効化）
3. Claude Code クラウドの定期タスク: リサーチプレビュー、最小1時間間隔。コンテナが毎回新しいので開始時 `import-snapshot`、終了時 `export-snapshot`→push が必須。
いずれもオーナーが予算を設定・署名してから有効化してください。
