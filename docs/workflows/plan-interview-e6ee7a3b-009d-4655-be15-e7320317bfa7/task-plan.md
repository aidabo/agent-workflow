# Task plan

## ghapp-architecture-permissions

- summary: GitHub Appの境界・最小権限・Installation/allowlistの設計と権限検証
- goal: GitHub Appを個人repo・組織repoで最小権限運用するため、現行gh/cross-review/monitor/orchのAPI操作を棚卸しし、Installation・repo allowlist・必要/拒否権限・tenant/secret境界を設計し、設定で権限逸脱を検証できる契約を実装する。
- next_action: 現行のgh/cross-review/monitor/orch/merge-gate等のAPI操作を棚卸しし、Metadata read・Pull requests read・Checks read・Issues/PR comments write・必要なlabel操作の権限表と、Contents write/merge/release/webhook/auto-mergeを拒否する境界をdocs/diagramへ記録する。あわせてGitHub App設定（app_id/secret参照/installation_id/repo allowlist/permission policy）のschemaと検証テストを追加し、個人Installationから組織Installationへの切替条件を定義する。 権限表には、PR作成（bin/agent-pr-create の gh pr create）・docs PR の git push（bin/agent-workflow-docs-pr）・cross-review.sh の git fetch は App token の対象外で既存の gh/git 認証（人）のままであること、App は Pull requests write・Contents read/write を持たない（Contents read も不要）ことを明記する。Retry-After / x-ratelimit-reset のヘッダー対応は未実装であり新規実装対象であることを明記する。先行 Phase 0（plan-interview-2c874345-152d-436b-9637-d59504cb8219/decision-record.md）の人の Go 判断と証拠が記録されていることを実装開始条件として扱う。
- depends_on: なし
- status: docs / idle / ready
## ghapp-token-broker

- summary: Installation token brokerとGH_TOKEN連携の実装
- goal: GitHub Appの短命Installation tokenを安全に発行・更新し、期限切れ・失敗時にGitHub操作だけを停止してcacheと状態表示を維持しながら、gh/cross-review/monitor/orchへ同じ契約でGH_TOKENを供給する（PATへの自動フォールバック禁止・token値を保存/出力しない）。
- next_action: GitHub App JWT署名とInstallation access tokenの発行・期限前更新・失効の状態機械、期限閾値、排他/冪等更新、失敗時停止と人手復旧、token値のログ/状態ファイル/reviewマスクを実装し、cross-review/gh_api_guard.py・monitor/orchのgh呼び出しへGH_TOKENを注入するラッパーとテストを追加する。既存のcooldown・cache・retry-afterは維持し、PATは人が明示設定した場合だけ使う。 現行 cross-review/gh_api_guard.py は固定の指数backoffだけで Retry-After / x-ratelimit-reset を読まないため、ヘッダーに基づく再開時刻の対応も新規実装として追加する。
- depends_on: ghapp-architecture-permissions
- status: docs / idle / ready
## ghapp-orch-control-plane

- summary: monitor/@orchの認証状態・停止・復旧・監査表示の実装
- goal: GitHub App導入時の認証主体（App/installation）、対象repo、token期限、rate_limit、cooldown、停止理由、人手復旧操作、次回再開時刻をmonitorと@orch status/tasksで表示・追跡し、auth outage時に自動停止・条件付き再開できるようにする。
- next_action: monitor_data.py/status.py/gh_api_guardの状態を拡張し、installation identity・token状態・rate_limit/cooldown・停止理由・次回再試行・復旧コマンドを表示する。continue/paused/blocked/cancelled/doneとnext_actionを必須化し、App発行失敗・期限切れ・権限不足でGitHub操作をpaused/blockedにしてcacheと状態表示を維持し、reset/Retry-Afterまたは再発行成功後に自動再開するテストを追加する。 gh_api_guard.py の Retry-After / x-ratelimit-reset 対応は新規実装（ghapp-token-broker）として接続する。
- depends_on: ghapp-architecture-permissions, ghapp-token-broker
- status: docs / idle / ready
## ghapp-rollout-security

- summary: 段階導入・dry-run検証・明示ロールバックの実装と検証
- goal: t07の1repo dry-runから複数repo、組織repoへ段階導入でき、PR一覧・metadata・review・label操作、期限更新/停止、秘密非漏えい、cooldown/cache維持を検証可能にし、緊急時は人が明示設定するPATロールバックと復旧手順を整備する。
- next_action: t07の1repo dry-runで対象repo制限・認証主体・権限・token期限を確認する検証スクリプト/テストを追加し、複数repoから組織repoへの段階導入matrixとentry/exit/停止条件を定義する。PR一覧・PR metadata・review・必要label操作のsmoke、rate_limit/cooldown/secondary limit維持、秘密漏えい検査、人手明示PATロールバックと復旧runbookの検証を実装・文書化する。
- depends_on: ghapp-architecture-permissions, ghapp-token-broker, ghapp-orch-control-plane
- status: docs / idle / ready
## ghapp-docs-config-tests

- summary: 設定例・docs・テスト計画・停止復旧手順の整備
- goal: 別開発者と組織管理者が同じ設定契約でGitHub Appを準備・導入・運用・停止・復旧できるよう、秘密を含まない設定例、移行手順、docs/diagram、テスト/検証計画、停止・復旧・ロールバック手順を整備する。
- next_action: 環境変数/config.local.sh/secret参照の設定例（token値や秘密を含めない）、GitHub App作成・組織承認・installation手順、既存PAT運用との差分と移行、identity/rate_limit監査、monitor表示、停止復旧・人手ロールバック、テスト方針をdocs/diagramにまとめ、各受入条件とテスト/evidenceの対応表を作る。 PR作成・git push・git fetch を App token の対象外とする認証境界と、先行 Phase 0 の Go 判断・evidence への参照を docs に含める。
- depends_on: ghapp-architecture-permissions, ghapp-token-broker, ghapp-orch-control-plane, ghapp-rollout-security
- status: docs / idle / ready
