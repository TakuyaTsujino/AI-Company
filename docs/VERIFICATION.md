# 検証結果（Mock と 実サービス を区別）

## A. 自動テスト `python -m pytest -q tests` → 45 passed（2026-12-13）
LLMは **MockRunner（台本どおりに返す偽エージェント）**。ffmpegによる描画と機械検査、SQLite、ガードフックは **本物**。

| 受入基準 | テスト | 種別 |
|---|---|---|
| 複数エージェントが独立して業務を実行 | test_multi_agent_end_to_end_handoff, test_parallel_workers_run_independent_tasks | Mock LLM |
| 前工程の成果物が後工程へ渡る | 同上, test_video_end_to_end_real_render, test_video_script_revision_then_stop | Mock LLM + 実ffmpeg |
| セッション終了後も履歴が残る | test_persistence_after_reopen, test_snapshot_roundtrip_survives_container_loss | 実SQLite |
| 再起動後に再開できる | test_resume_after_crash, test_reconciler_recovers_crash_between_complete_and_advance | 実 |
| 同じ業務を重複実行しない | test_no_duplicate_claims_across_processes（6プロセス）, test_idempotent_creation, test_tick_is_single_instance | 実 |
| 基準未達の成果物は公開されない | test_low_quality_never_reaches_outbox, test_llm_pass_cannot_override_deterministic_fail, test_llm_factual_error_blocks_even_if_score_high, test_tampered_video_is_not_packaged | Mock LLM |
| 未承認の支出・外部操作を阻止 | test_external_actions_require_single_use_owner_approval, test_claude_code_hook_blocks_owner_and_outward_actions, test_guard_blocks_push_to_main, test_persist_refuses_public_repo | 実 |
| 予算超過・無限ループを防止 | test_budget_exceeded_halts_workflow, test_agent_errors_retry_then_fail, 差し戻し上限のテスト | Mock LLM |
| 収益・支出・KPIを正しく記録 | test_finance_only_verified_revenue_counts, test_agent_costs_are_metered_into_ledger, test_analytics_import_measured | 実 |
| 緊急停止 | test_emergency_stop_blocks_ticks_and_is_resumable, test_emergency_stop_kills_running_agent_process（偽CLIをkill）, test_repo_stop_file_halts_everything | 実 |
| 実測に基づく改善案 | test_improvement_proposals_from_measured_failures, test_prompt_adopted_only_with_measured_gain | Mock LLM |
| スマホからの承認 | test_phone_approval_via_main_branch_files | ファイル入力はMock（gitは未通過） |
| チェックを実出力で較正 | test_checks_calibrated_on_real_agent_outputs, test_disclaimer_check_regression_real_wording | 実出力を固定データとして使用 |

## B. 実サービスでの実行（claude -p, 2026-12-13）
| 実行 | 結果 | 実測AI費用（定価換算） |
|---|---|---|
| 科学記事 run1 | 差し戻し2回で停止。**原因は私のチェックのバグ**（免責文の完全一致） | $0.386 |
| 科学記事 run2 | 完走し、承認待ちへ（承認#1） | $0.282 |
| 動画 run3 / run5 | 差し戻し2回で停止。**原因は同じ種類のチェックのバグ**（「一般情報」「Ten→10」） | $0.290 / $0.250 |
| 動画 run4 | 差し戻し1回で合格 → 描画 → 機械検査 → 承認待ち | $0.185 |
| 動画 run6 / run7 | 差し戻しなしで合格 → 描画 → 機械検査 → 承認待ち | $0.072 / $0.084 |
| 再描画（run4・6・7） | 改行と出典表示を修正。AI呼び出しなし | $0 |
| **合計** | 33回のエージェント実行 | **$1.548** |

- 2回の並列実行（workers=2）で、独立したclaudeプロセスが同時に動いたことを確認した。
- 3本の動画のsha256と承認内容が一致することを確認した。動画は非公開アーティファクトに置いている。
- **未検証**:
  - 実プラットフォームへの投稿（未実装）
  - 実際の視聴データの取り込み（CSVの取り込みはテストのみ）
  - クラウド定期タスクによる自動実行（未作成）
  - `persist` によるpush（リポジトリがpublicのため拒否される動作のみ確認）
  - GitHubのmainからの承認反映（実リポジトリでは未通過）
  - 人間による動画の評価

## C. 独立レビュー（5エージェント・10分野）で見つかり、修正したもの
- 修正済み:
  - 実行器のデッドロック
  - kill・タイムアウト時の費用計上漏れ
  - 完了直後にクラッシュするとワークフローが止まったままになる問題（reconcilerを追加）
  - 1タスクの例外でtick全体が中断する問題
  - コンテナ再起動でSTOPが消える問題
  - スナップショット保護、`main` へのpush・強制pushの拒否、パスの正規化
  - レビュー対象と出力ファイルのハッシュ照合
  - インジェクション疑いソースの隔離
  - 数値と原著の照合（動画）
  - 著者名の欠落
  - 公開リポジトリへのデータpushの停止
- 未修正（既知）: 「未解決のリスク」（README末尾）を参照。
