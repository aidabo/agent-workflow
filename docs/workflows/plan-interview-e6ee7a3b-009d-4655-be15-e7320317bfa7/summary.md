# Workflow summary: 対象repoだけに最小権限でアクセスする短命Installation tokenを、cross-review・monitor・orch・ghで安全に利用できる。

- requirement: `interview-e6ee7a3b-009d-4655-be15-e7320317bfa7` (clarified)
- plan: `plan-interview-e6ee7a3b-009d-4655-be15-e7320317bfa7` (draft)

## 仕様

- 背景: 複数開発者と組織リポジトリへの移行に備え、agent-workflowのGitHub API認証を個人PAT共有からGitHub Appへ段階移行する。
- 問題: 複数マシン・複数プロジェクトで同じ個人PATを使い、GitHub APIのrate limitと認証主体の分離が難しい。
- 期待結果: 対象repoだけに最小権限でアクセスする短命Installation tokenを、cross-review・monitor・orch・ghで安全に利用できる。
- リスク: high

### 対象

- GitHub AppとInstallationの設計・権限
- Installation token発行・更新ラッパーとGH_TOKEN連携
- 個人repoから組織repoへの段階導入
- identity・rate_limit・監査ログ
- 失敗時停止、人手復旧、明示ロールバック
- config/docs/testsとmonitor表示

### 対象外

- GitHub App webhookの導入
- 自動merge・release・Contents write
- 既存pollingをApp導入だけで廃止すること

### 現在のreview状態

- status: `changes_requested`

### 制約

- 短命tokenを使いtoken値をログに残さない
- PATへの自動フォールバックは禁止
- 発行失敗・期限切れ・権限不足時はGitHub操作を停止しcacheと状態表示を維持
- 既存の polling・cache・cooldown・固定指数backoff を継続し、Retry-After / x-ratelimit-reset のヘッダー対応は新規実装として扱う（現行 gh_api_guard.py はヘッダーを読まない）
- 組織管理者のApp承認とsecret保管が必要
- App Installation token の権限は API の読み取り・コメント・label 操作（Metadata read・Pull requests read・Checks read・Issues/PR comments write・必要な label 操作）に限定し、Pull requests write・Contents read/write は与えない。PR 作成（gh pr create）・git push・git fetch は App token を使わず既存の gh/git 認証（人）のままにする
- 先行 Phase 0（plan-interview-2c874345-152d-436b-9637-d59504cb8219 の decision-record.md・phase0-execution.md）の計測結果を基に人が導入可（Go）と判断し、その証拠を記録するまで本実装タスクを開始しない。計測を待たない例外は人が理由と範囲を記録する

### 完了条件

- t07の1repo dry-runで対象repo制限と認証主体を確認できる
- 複数repoと組織repoへ段階拡大できる
- PR一覧・PR metadata・review・必要なlabel操作が動く
- token期限前更新と期限切れ停止が動く
- rate_limitとinstallation identityをmonitorと監査で確認できる
- tokenや秘密がrepo・ログ・reviewへ漏えいしない
- 既存のcooldown・cache・固定指数backoff・secondary rate limit対策が維持され、Retry-After / x-ratelimit-reset のヘッダー対応が新規実装として検証される
- 設定、docs、テスト、停止・復旧手順が整備される
- App token は API 操作（Metadata read・Pull requests read・Checks read・Issues/PR comments write・必要な label 操作）に限定され、PR 作成・git push・git fetch は既存の gh/git 認証のままで、Pull requests write / Contents read/write を使わない
- 先行 Phase 0 の計測結果と人の Go 判断（decision-record.md・phase0-execution.md）へのリンクがあり、未通過では実装タスクを開始しない

## Task

### 1. `ghapp-architecture-permissions` — GitHub Appの境界・最小権限・Installation/allowlistの設計と権限検証

- goal: GitHub Appを個人repo・組織repoで最小権限運用するため、現行gh/cross-review/monitor/orchのAPI操作を棚卸しし、Installation・repo allowlist・必要/拒否権限・tenant/secret境界を設計し、設定で権限逸脱を検証できる契約を実装する。
- next action: 現行のgh/cross-review/monitor/orch/merge-gate等のAPI操作を棚卸しし、Metadata read・Pull requests read・Checks read・Issues/PR comments write・必要なlabel操作の権限表と、Contents write/merge/release/webhook/auto-mergeを拒否する境界をdocs/diagramへ記録する。あわせてGitHub App設定（app_id/secret参照/installation_id/repo allowlist/permission policy）のschemaと検証テストを追加し、個人Installationから組織Installationへの切替条件を定義する。 権限表には、PR作成（bin/agent-pr-create の gh pr create）・docs PR の git push（bin/agent-workflow-docs-pr）・cross-review.sh の git fetch は App token の対象外で既存の gh/git 認証（人）のままであること、App は Pull requests write・Contents read/write を持たない（Contents read も不要）ことを明記する。Retry-After / x-ratelimit-reset のヘッダー対応は未実装であり新規実装対象であることを明記する。先行 Phase 0（plan-interview-2c874345-152d-436b-9637-d59504cb8219/decision-record.md）の人の Go 判断と証拠が記録されていることを実装開始条件として扱う。
- depends_on: なし
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 現行gh/cross-review/monitor/orch/merge-gate等の全GitHub API操作と必要権限の対応表、および拒否する権限（Contents write/merge/release/webhook/自動merge等）がdocs/diagramにある
- app_id・秘密鍵の参照・installation_id・対象repo allowlist・権限ポリシーの設定契約があり、秘密値を含まずに検証・表示できる（テスト付き）
- 個人Installationと組織Installationの対象repo・組織承認・切替条件、およびtenant/計画/秘密の境界が定義される
- 権限不足・allowlist外repo・禁止権限を検出した場合にGitHub操作を開始しない検証テストがある
- PR作成（bin/agent-pr-create）・docs PR の git push（bin/agent-workflow-docs-pr）・cross-review.sh の git fetch は App token を使わない既存の gh/git 認証であり、App に Pull requests write・Contents read/write を与えない境界が権限表に明記される
- 先行 Phase 0（decision-record.md）の計測結果と人の Go 判断を実装開始条件とし、未通過では実装タスクを開始しないことが明記される

### 2. `ghapp-token-broker` — Installation token brokerとGH_TOKEN連携の実装

- goal: GitHub Appの短命Installation tokenを安全に発行・更新し、期限切れ・失敗時にGitHub操作だけを停止してcacheと状態表示を維持しながら、gh/cross-review/monitor/orchへ同じ契約でGH_TOKENを供給する（PATへの自動フォールバック禁止・token値を保存/出力しない）。
- next action: GitHub App JWT署名とInstallation access tokenの発行・期限前更新・失効の状態機械、期限閾値、排他/冪等更新、失敗時停止と人手復旧、token値のログ/状態ファイル/reviewマスクを実装し、cross-review/gh_api_guard.py・monitor/orchのgh呼び出しへGH_TOKENを注入するラッパーとテストを追加する。既存のcooldown・cache・retry-afterは維持し、PATは人が明示設定した場合だけ使う。 現行 cross-review/gh_api_guard.py は固定の指数backoffだけで Retry-After / x-ratelimit-reset を読まないため、ヘッダーに基づく再開時刻の対応も新規実装として追加する。
- depends_on: ghapp-architecture-permissions
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- GitHub App認証で短命Installation tokenを発行・期限前更新・期限切れ失効でき、状態機械（valid/refreshing/expired/error）と冪等な更新がテストで検証される
- gh/cross-review/monitor/orch/merge-gate の GitHub API 呼び出し（PR 作成・git push・git fetch を除く。これらは既存の gh/git 認証のまま）が同じ broker 経由で GH_TOKEN を受け取り、対象repo・権限に限定される
- 発行失敗・期限切れ・権限不足時はPATへ自動フォールバックせずGitHub操作を停止し、cache・task状態・monitor表示は継続する
- token値・秘密鍵・Authorizationヘッダがログ・状態ファイル・repo・review成果物へ出ないことをマスキング/secret-scanテストで確認する
- 既存の共有cooldown・固定指数backoff・cacheの挙動が維持され、Retry-After / x-ratelimit-reset を読んで再開時刻を決めるヘッダー対応が新規実装としてテストされる（現行 gh_api_guard.py は固定指数backoffのみでヘッダーを読まない）

### 3. `ghapp-orch-control-plane` — monitor/@orchの認証状態・停止・復旧・監査表示の実装

- goal: GitHub App導入時の認証主体（App/installation）、対象repo、token期限、rate_limit、cooldown、停止理由、人手復旧操作、次回再開時刻をmonitorと@orch status/tasksで表示・追跡し、auth outage時に自動停止・条件付き再開できるようにする。
- next action: monitor_data.py/status.py/gh_api_guardの状態を拡張し、installation identity・token状態・rate_limit/cooldown・停止理由・次回再試行・復旧コマンドを表示する。continue/paused/blocked/cancelled/doneとnext_actionを必須化し、App発行失敗・期限切れ・権限不足でGitHub操作をpaused/blockedにしてcacheと状態表示を維持し、reset/Retry-Afterまたは再発行成功後に自動再開するテストを追加する。 gh_api_guard.py の Retry-After / x-ratelimit-reset 対応は新規実装（ghapp-token-broker）として接続する。
- depends_on: ghapp-architecture-permissions, ghapp-token-broker
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- monitorと@orch status/taskで認証主体（App/installation）、対象repo、token期限、rate_limit、cooldown、停止理由、次回試行、人手復旧方法が確認できる
- App認証失敗・期限切れ・権限不足・rate limit時にGitHub操作だけが停止し、state/継続中のcache表示とtask追跡は維持される
- continue/paused/blocked/cancelled/doneとnext_actionがtask/plan/表示に残り、放置や再発を検知できる
- reset/Retry-Afterまたはtoken再発行成功後の自動再開条件と、人手復旧・監査ログのテストがある（Retry-After / x-ratelimit-reset のヘッダー読み取りは gh_api_guard.py の新規実装として ghapp-token-broker で行う）

### 4. `ghapp-rollout-security` — 段階導入・dry-run検証・明示ロールバックの実装と検証

- goal: t07の1repo dry-runから複数repo、組織repoへ段階導入でき、PR一覧・metadata・review・label操作、期限更新/停止、秘密非漏えい、cooldown/cache維持を検証可能にし、緊急時は人が明示設定するPATロールバックと復旧手順を整備する。
- next action: t07の1repo dry-runで対象repo制限・認証主体・権限・token期限を確認する検証スクリプト/テストを追加し、複数repoから組織repoへの段階導入matrixとentry/exit/停止条件を定義する。PR一覧・PR metadata・review・必要label操作のsmoke、rate_limit/cooldown/secondary limit維持、秘密漏えい検査、人手明示PATロールバックと復旧runbookの検証を実装・文書化する。
- depends_on: ghapp-architecture-permissions, ghapp-token-broker, ghapp-orch-control-plane
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- t07の1repo dry-runで対象repo allowlist・installation identity・権限・token期限を確認でき、allowlist外repoが拒否される
- 複数repo・組織repoへの段階導入マトリクス（entry/exit/停止条件）と、PR一覧・PR metadata・review・必要label操作のsmokeテストがある
- token期限前更新・期限切れ停止・GitHub失敗時のcache/cooldown/retry-after維持・二次rate limit対策維持を検証できる
- token/秘密がrepo・ログ・reviewへ出ないことをsecret scanで確認し、AppとPATが自動混在しない契約をテストする
- 人手で明示設定するPATロールバック、停止・復旧runbook、監査証跡の検証項目がある
- 先行 Phase 0 の Go 判断と evidence がない状態では段階導入を開始せず、見送り・延期の場合は実装しない

### 5. `ghapp-docs-config-tests` — 設定例・docs・テスト計画・停止復旧手順の整備

- goal: 別開発者と組織管理者が同じ設定契約でGitHub Appを準備・導入・運用・停止・復旧できるよう、秘密を含まない設定例、移行手順、docs/diagram、テスト/検証計画、停止・復旧・ロールバック手順を整備する。
- next action: 環境変数/config.local.sh/secret参照の設定例（token値や秘密を含めない）、GitHub App作成・組織承認・installation手順、既存PAT運用との差分と移行、identity/rate_limit監査、monitor表示、停止復旧・人手ロールバック、テスト方針をdocs/diagramにまとめ、各受入条件とテスト/evidenceの対応表を作る。 PR作成・git push・git fetch を App token の対象外とする認証境界と、先行 Phase 0 の Go 判断・evidence への参照を docs に含める。
- depends_on: ghapp-architecture-permissions, ghapp-token-broker, ghapp-orch-control-plane, ghapp-rollout-security
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 環境変数・config.local.sh・secret参照・repo allowlistの設定例にtoken値/秘密鍵を含めず、GitHub App作成・組織承認・installation手順と既存PATとの差分/移行手順がある
- 設定・docs・diagram・テスト計画/検証matrix・停止復旧/明示ロールバック手順が各task成果物と受入条件へ紐づく
- 別開発者・組織管理者が同じ手順で準備でき、token/秘密をrepo・ログ・reviewへ書かない運用と監査項目が明記される
- 実装PRのテスト実行コマンド、CI/ローカル検証、既存cooldown/cache/secondary limitの回帰確認手順が整備される
- PR作成・git push・git fetch を App token の対象外とする認証境界と、先行 Phase 0 の Go 判断・evidence への参照が docs に含まれる
