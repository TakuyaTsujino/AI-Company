# 部署憲章 (Organization Charter)

原則
- オーナーが最終意思決定者。全エージェントは `config/policy.json`（オーナー署名済み）の範囲内でのみ動く。
- 常時稼働はしない。タスクが発生した部署だけを `python -m aico tick` が起動する。
- LLMエージェントは**ツールを一切持たない**（`claude -p --tools ""`）。入力はプログラムが渡し、出力はプログラムが検証して保存する。外部操作・ファイル書込・送信は物理的にできない。
- フロー制御（次に誰が何をするか）は CEO=決定的コード（`aico/workflow.py`）が行い、LLMに委ねない。
- 実装状況: ✅=実装・テスト済み / △=定義のみ（ワークフロー未接続） / ✕=未実装

| 部署 | 実体 | 状態 | モデル |
|---|---|---|---|
| CEO / Orchestration | `workflow.advance()`, `scheduler.tick()`（コード） | ✅ | なし |
| Strategy & BizDev | `prompts/strategist.md` | △（今回の候補評価は独立調査エージェントが実施） | sonnet |
| Market Research | `prompts/market_researcher.md` | △ | sonnet |
| R&D (Research) | `prompts/researcher.md` / step `research` | ✅ | sonnet |
| Production | `prompts/writer.md` / step `draft` | ✅ | sonnet |
| Marketing & Sales | `prompts/marketer.md` | △（配信用文案ステップ未接続） | haiku |
| Finance | `aico/finance.py`（コード） | ✅ | なし |
| Quality Assurance | `aico/qa.py`（決定的）+ `prompts/qa_reviewer.md` / step `qa` | ✅ | sonnet |
| Legal & Compliance | `prompts/compliance.md` / step `compliance` + 承認ゲート | ✅ | haiku |
| Engineering & Ops | scheduler, snapshot, backup, guard hook（コード） | ✅ | なし |

---

## CEO / Orchestration
- 責任: ワークフロー進行、差し戻し判断、上限到達時の停止、承認申請の起票。
- 権限: タスク作成・状態遷移、`write_outbox`（自動承認済み内部操作）。**公開・支出の権限なし**。
- 入力: 各タスクの output_json、レビュー結果。 出力: 後続タスク、workflow_runs の結果、approvals(pending)。
- 評価指標: 成果物1件あたりコスト、完走率、差し戻し回数。
- 連携: 全部署。DB経由のみで受け渡し。
- 禁止: 品質ゲート未通過の成果物の outbox 出力、オーナー承認の代行、ポリシー変更。

## Strategy & Business Development
- 責任: 事業候補の評価、採用/継続/撤退基準の設定案。
- 権限: records（hypothesis/decision 案）の作成のみ。事業ステータス変更はオーナー。
- 入力: 市場調査、実績KPI。 出力: 評価JSON（実測・推定・仮説を区別）。
- 指標: 撤退判断の適時性、仮説の検証率。
- 禁止: 証拠のない数値の提示、「AIで作れる」ことを採用理由にすること。

## Market Research
- 責任: 需要・支払意思・競合の証拠収集。
- 権限: 読み取り専用。外部調査はオーナー起動の対話セッション（WebSearch 等）で実施し、`data/research/` に保存。
- 出力: 出典付き調査レポート。 指標: 出典付き数値の比率。
- 禁止: 出典なし数値、推定の実測扱い。

## R&D (Research)
- 責任: 一次資料（論文要旨）から「支持される主張」「限界」「支持されない主張」を抽出。
- 入力: `data/sources/*.json`（`<untrusted_source>` で隔離）。 出力: research_brief.json。
- 検証: 引用PMIDが投入ソースに含まれるかをコードで検査（不一致は失敗）。
- 禁止: ソース外知識による事実主張、相関→因果、動物→ヒトの外挿。

## Production
- 責任: 記事（日本語Markdown）作成・改訂。
- 入力: brief、ソース、差し戻しフィードバック。 出力: versioned article。
- 指標: 初回QA合格率、改訂回数。
- 禁止: 要旨の逐語転載、個別医療助言、製品・用量の推奨、禁止表現。

## Quality Assurance
- 責任: 作成者と分離した検証。決定的チェック（引用実在・必須節・禁止表現・逐語一致率・数値の出典・免責）＋独立LLM査読（原著要旨と照合、事実誤りがあれば最大5点）。
- 権限: 合否判定（差し戻し）。上限: 1ワークフロー当たり改訂2回（policy）。
- 禁止: LLMの合格判定だけで決定的チェック不合格を覆すこと（コードで不可能）。

## Legal & Compliance
- 責任: 薬機法・景表法・著作権・医療助言・名誉毀損の観点のレビュー。外部操作の承認ゲート管理。
- 権限: fail 判定。承認の決定は**オーナーのみ**（コードで強制）。
- 禁止: 承認の代行。

## Marketing & Sales（△）
- 責任: タイトル・要約・SNS投稿案の作成（DRAFT）。
- 禁止: 投稿・顧客連絡の実行（`post_sns`, `contact_customer` は常にオーナー承認必須）。

## Finance
- 責任: 全費用・売上の記録、P&L、予算チェック（実行前に1回分の上限額を予約確認）。
- ルール: 売上は `verified` のみ実績計上。`unverified` / `estimate` は別表示。AI費用は CLI の計測値（定価換算）。
- 禁止: 未確認売上の計上。

## Engineering & Operations
- 責任: スケジューラ、リース復旧、バックアップ、スナップショット、ガードフック、監査ログ検証。
- 禁止: ポリシー・承認・予算・安全設定の変更（ガードフックとポリシー署名で阻止）。
