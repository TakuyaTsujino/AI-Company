# クラウド実行環境の調査結果（2026-12-13, Claude Code on the web / iPhone から起動）

実測した項目と、公式ドキュメントで確認した項目を分けて書く。

## 実測
| 項目 | 結果 |
|---|---|
| CPU / メモリ / GPU | 4 vCPU / 15 GB / **GPUなし** |
| ディスク | 空き約60 GB（セッションごとの割り当て。**コンテナ破棄で消える**） |
| Claude CLI | 2.1.346。`claude -p` はセッション認証で動作（`ANTHROPIC_API_KEY` なし）。`total_cost_usd` は定価換算の推定値 |
| エージェントの隔離 | `claude -p --tools "" --strict-mcp-config --setting-sources ""` でツールもMCPも持たない実行ができた。入力1,196トークン、1回 $0.00034（haiku）。既定設定は約2.4万トークン、$0.0023 |
| 動画ツール | ffmpeg（libx264, aac）、ffprobe、ImageMagick、Pillow 13、numpy |
| 日本語フォント | IPAゴシック、WenQuanYi |
| 日本語の改行 | budoux（PyPI, Apache-2.0）をインストールでき、オフラインで動いた |
| 音声合成 | **なし**。aptに espeak-ng が無い。edge-tts は非公式APIで、許可ホスト外のため不採用 |
| 動画生成AI | なし（GPU無し・外部API無し）。字幕カードとffmpegで描画する方式にした |
| エンコード速度 | 34〜41秒の1080×1920動画が数秒で完成（`render`ステップは数秒） |
| ネットワーク | 許可リスト方式。github.com, api.github.com, PyPI/npm 等のみ。**NCBI E-utilities・Crossref・arXiv は403** |
| 論文取得 | PubMed は対話セッションのMCPでのみ取得可。子プロセスの `claude -p` からはMCPを使えない |
| GitHub | トークンは**オーナー本人のアカウント**（admin）。push・API読み取りは可。**リポジトリ設定の変更（private化）はプロキシが拒否** |
| リポジトリの公開範囲 | **public**（2026-12-13時点） |
| Claudeアーティファクト | 非公開ページとして、mp4を含む複数ファイルを公開できる（1ファイル32 MiBまで）。iPhoneのClaudeアプリで閲覧可 |

## 公式ドキュメントで確認（code.claude.com, 2026-12-13）
- Subagents（`.claude/agents/*.md`）: 安定機能。`claude -p --agent` で起動できる
- Agent Teams: **実験的機能**。`-p`（非対話）では起動しない → 不採用
- Hooks（PreToolUse, exit 2 で拒否）: 安定機能 → `.claude/hooks/guard.py` で使用
- `--max-budget-usd` / `--max-turns`: print モードで使える → 1回あたりの上限として使用
- 定期実行:
  - クラウドの定期タスク（scheduled tasks）: リサーチプレビュー。最短1時間間隔。毎回新しいコンテナで動く
  - GitHub Actions（claude-code-action v1）: `ANTHROPIC_API_KEY` か OAuth トークンが必要
  - `/loop`: セッション中だけ有効。永続しない

## 設計上の結論
1. **一時ストレージを永続ストレージとして扱わない。** 記憶は SQLite → JSONL スナップショット → git で永続化する（`python -m aico persist`）。動画は git（private の場合のみ）と、非公開アーティファクトに置く。
2. `persist` は、**リポジトリが public の間は業務データと動画のpushを拒否する**（実装・テスト済み）。
3. 定期実行の第一候補は、クラウド定期タスクで `python -m aico cycle` を回す方式。cycle は「記憶の復元 → main の承認ファイル反映 → tick → persist」を行う。**作成にはオーナーの承認が必要なので、未作成。**
4. 承認はスマホから行う: GitHub の main ブランチに `control/approvals/<id>.approve` をコミットする。停止は `control/STOP` を作る。
5. 制約: GitHubの操作者は常にオーナー名義になるため、Claudeの操作とオーナーの操作を暗号的には区別できない。分離はハーネスのルール、ガードフック、ハッシュ照合、監査ログに依存する。厳密に分けるには、エージェント専用のGitHubアカウントを作り、mainを保護する。
