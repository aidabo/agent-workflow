# Workflow summary: Phase 0のdocs・diagram・検証計画を先にレビュー可能な形で作成し、本実装は別high-risk計画として明示的に分離する。

- requirement: `interview-052fca37-f88a-48dc-b836-21af0fbadccc` (clarified)
- plan: `plan-interview-052fca37-f88a-48dc-b836-21af0fbadccc` (draft)

## 仕様

- 背景: GitHub App移行は本実装を伴うと高リスクになるため、先に設計・検証だけを独立したPhase 0として確定する。
- 問題: 既存計画でhigh-risk境界と成果物の所在が十分に分離されず、plan approve前にdocs PRとcross-reviewが必要な理由が分かりにくかった。
- 期待結果: Phase 0のdocs・diagram・検証計画を先にレビュー可能な形で作成し、本実装は別high-risk計画として明示的に分離する。
- リスク: medium

### 対象

- 現行gh/cross-review/monitor/orch認証経路の棚卸し
- GitHub App・Installation・最小権限の設計
- token broker契約とGH_TOKEN境界の設計
- monitor/@orchの認証状態・停止・復旧状態機械
- cache/cooldown/rate limitの検証計画
- 個人repoから組織repoへのentry/exit条件
- docs/**・diagram・workflow docs PRの成果物契約

### 対象外

- GitHub Appの作成・installation
- secretやtokenの発行・切替
- 本番repoへの認証変更
- webhook・自動merge・Contents write
- 本実装の開始

### 現在のreview状態

- status: `changes_requested`

### 制約

- Phase 0は設計・検証のみでmedium riskに限定
- この計画草案 PR（#242）は review 用とし、実成果物（権限表・状態機械 diagram・段階導入 matrix・decision record）は plan approve 後に別 branch・別 PR で作成・cross-review する（同一 docs branch を再利用しない）
- plan approve 前にこの計画草案 PR の cross-review を完了する。承認後の実成果物は別 PR で cross-review し、その完了を Phase 0 完了条件にする
- token値やsecretをdocs・ログに記録しない
- 本実装は別high-risk計画として人の承認を要する
- 先行計画 plan-interview-2c874345-152d-436b-9637-d59504cb8219 の decision-record.md / phase0-execution.md の計測結果と人の Go/no-go 判断（導入・見送り・段階導入）を、本計画の成果物を後続 high-risk 本実装へ引き継ぐ条件とする。本計画はその判断を代替・先取りしない
- monitor/@orch の rate limit・停止・再開表示契約は先行計画の monitor-rate-control を正本とし、ghapp-phase0-state-contract は GitHub App の認証・token 状態に限定して参照する（重複定義しない）

### 完了条件

- 現行API操作と必要権限の一覧がdocsにある
- 認証・token・停止・復旧の状態機械diagramがある
- monitor/@orchの表示契約とnext_actionが定義される
- rate limit・cache・cooldownの検証手順がある
- 段階導入のentry/exit/rollback条件がある
- 計画草案の workflow docs PR（#242）が review 用として作成され cross-review 可能であり、実成果物は plan approve 後の別 branch・別 PR で cross-review されることが明記される
- 先行 decision-record の計測結果と Go/no-go 判断を引継ぎ条件とし、monitor-rate-control を正本とする重複解消、Phase 0 完了条件、後続 high-risk 本実装計画への引継ぎが明記される

## Task

### 1. `ghapp-phase0-inventory` — Phase 0: 認証経路・API操作・最小権限の棚卸し

- goal: 現行のgh/cross-review/monitor/orch/merge-gate等のGitHub認証経路とAPI操作を棚卸しし、repo scope・必須/拒否権限・個人/組織Installation境界・rate_limit/cache/cooldownの現状をdocs/diagramで確定する。
- next action: リポジトリ内のgh呼び出し・gh_api_guard・cross-review/watch/monitor・orch/status・merge-gateの実装を確認し、API操作ごとの必要権限、対象repo/scope、認証主体、失敗時挙動、既存cooldown/cache/rate_limit対策、個人repoから組織repoのInstallation境界と禁止権限を一覧表とdiagramにまとめる。コードは実装せず、秘密値は記載しない。 現行 gh_api_guard.py が固定の指数backoffのみで Retry-After / x-ratelimit-reset を読まないこと、PR作成・git push・git fetch は App token の対象外とすることも棚卸しに含める。
- depends_on: なし
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- gh/cross-review/monitor/orch/merge-gate等の全GitHub API操作について、呼び出し元・operation・必要権限・対象repo/scope・失敗時挙動の権限表がある
- Metadata read・Pull requests read・Checks read・Issues/PR comments write・必要なlabel操作と、Contents write・merge・release・webhook・自動merge等の非対象/拒否権限が明記される
- 個人Installationと組織Installationの責任境界・repo allowlist・組織承認/secret保管の前提がdiagram化される
- 現行のrate limit・cache・cooldown・固定指数backoff・secondary limit対策の実装箇所と検証観点、および Retry-After / x-ratelimit-reset のヘッダー対応が未実装であること・PR作成/git push/git fetch の認証境界が棚卸しされている
- Phase 0ではコード変更・GitHub App作成/installation・secret/token発行/切替・本番認証変更を行わないことが明記される
- evidence artifact: [GitHub API 認証経路・権限棚卸し](github-api-permissions-inventory.md)（現行操作、将来の最小権限、個人/組織Installation境界、rate-limit/cache、Phase 0 boundary）

### 2. `ghapp-phase0-state-contract` — Phase 0: 認証・token・停止・復旧状態機械とmonitor/@orch契約

- goal: GitHub App/Installation token brokerとGH_TOKEN境界、token期限前更新/期限切れ・再発行、token失効時の停止理由・復旧条件をmonitor/@orchが追跡できる状態機械diagramと表示追加項目をdocsで定義する。monitor/@orchのrate limit/cooldown停止・再開表示契約は先行計画のmonitor-rate-controlを正本として参照し、本タスクはApp認証・token状態に限定して重複定義しない。
- next action: inventoryの権限・認証経路を入力に、token状態（valid/refreshing/expiring/expired/error）とGH_TOKEN境界、token失効時の停止（continue/paused/blocked/cancelled/done）・next_action必須化・停止理由・対象repo・次回再試行・人手復旧、PAT自動フォールバック禁止、cache/状態表示継続の遷移図とmonitor/@orchへの表示追加仕様を作成する。rate limit/cooldownの停止・再開契約は先にmonitor-rate-controlを正本として参照し、重複定義しない。
- depends_on: ghapp-phase0-inventory
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 認証・token発行/期限前更新/期限切れ停止・失敗の状態機械と、PAT自動フォールバック禁止・人手明示ロールバックの境界がdiagram化される
- token broker契約（GH_TOKENを渡す呼び出し経路、期限閾値、失敗時停止、token値/secretをログ・docs・repoへ残さない監査）とGH_TOKEN/secret境界が定義される
- monitor/@orchへの表示追加契約として認証主体・installation・対象repo・token期限・停止理由・次回再試行・人手復旧方法が定義され、rate limit/cooldownの停止・再開表示契約は先行計画のmonitor-rate-controlを正本として参照し重複定義しないことが明記される
- continue/paused/blocked/cancelled/doneとnext_actionが必須化され、発行失敗・期限切れ・権限不足時はGitHub操作のみ停止しcache/状態表示は維持される
- reset/Retry-Afterまたはtoken再発行成功・人手復旧後の再開条件と監査ログ項目が明確化される
- evidence artifact: [GitHub App token・停止・復旧契約](github-app-token-state-contract.md)（token state machine、GH_TOKEN/secret境界、task lifecycle、monitor/@orch表示、復旧とaudit）

### 3. `ghapp-phase0-rollout-matrix` — Phase 0: 段階導入・検証・停止/ロールバックmatrix

- goal: 本実装前にt07 1repo dry-runから複数repo・組織repoへの段階導入のentry/exit/停止/ロールバック条件と、rate_limit/cache/cooldown・権限・identity・PR/review/label・秘密非漏えいの検証手順をmatrix化する。
- next action: inventoryとstate-contractを入力に、t07 1repo dry-runから複数repo、組織repoの段階ごとのentry/exit/停止条件、rate_limit・secondary rate limit・cache/cooldown/retry-after維持、identity/installation/repo制限、PR一覧・metadata・review・label smoke、secret非漏えい、失敗時停止・人手復旧・明示PATロールバックの検証項目・fixture・期待結果・evidenceをverification matrixにまとめる。 先行decision-recordのGo/no-go gateとrelease boundaryに従い、Go判断前の実装や本番変更をentry条件に含めない。
- evidence artifact: [GitHub App rollout・verification matrix](github-app-rollout-verification-matrix.md)（t07 1repoから複数personal/org repoまでのgate、smoke/故障fixture、停止・rollback・引継ぎ条件）
- depends_on: ghapp-phase0-inventory, ghapp-phase0-state-contract
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- t07 1repo dry-runから複数repo、組織repoの各段階についてentry条件・exit条件・停止条件・ロールバック条件がmatrixになっている
- 対象repo制限・認証主体/installation identity・token期限・必要権限・PR一覧・PR metadata・review・label操作のsmoke検証手順と期待結果がある
- rate limit・secondary rate limit・cache・cooldown・retry-afterの維持と、GitHub取得停止中もmonitor/orch/state/cache表示が継続する検証手順がある
- token/秘密鍵/Authorizationヘッダがrepo・ログ・review・docsへ漏えいしないことを確認するsecret非漏えい検証と、失敗時停止・人手復旧・明示PATロールバックの検証がある
- 検証はPhase 0ではdocs/検証計画に限定し、本番repoへの認証変更やGitHub App作成/installationを伴わない
- 先行decision-recordのGo/no-go gate・release boundaryと整合し、Phase 0完了条件と本実装への引継ぎ条件が定義される

### 4. `ghapp-phase0-docs-pr` — Phase 0: 統合docs・diagram・検証計画とworkflow docs PR

- goal: inventory・state-contract・rollout-matrixの成果物をdocs/**・diagram・summary・verification matrix・decision recordとして統合し、plan approve後の別branch・別PRでcross-review可能にし、Phase 0完了条件と別high-risk本実装計画への引継ぎを明示する（#242は計画草案のreview用で実成果物を載せない）。
- next action: 先行3タスクの成果物を統合し、plan approve後に別branch（例: docs/ghapp-phase0-artifacts）・別PRでdocs/**・diagram・権限表・状態機械・段階導入matrix・decision record・secretを扱わない注意・Phase 0完了条件と本実装high-risk計画への引継ぎ/未決事項をまとめてcross-review待ちにする。#242のdocs branchは再利用しない（bin/agent-workflow-docs-prはOPEN PRのないbranchでのみ新規PRを作る）。
- depends_on: ghapp-phase0-inventory, ghapp-phase0-state-contract, ghapp-phase0-rollout-matrix
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 現行API操作と必要権限の一覧、認証・token・停止・復旧の状態機械diagram、monitor/@orchの表示契約とnext_action、rate limit・cache・cooldownの検証手順、段階導入のentry/exit/rollback条件が同一workflow docsへ統合される
- 成果物の所在（docs/**・diagram・summary・plan・task-plan・verification-matrix・decision record）とPhase 0完了条件が明記される
- Phase 0は設計・検証のみで、GitHub App作成/installation・secret/token発行/切替・本番repo認証変更・webhook・自動merge・Contents write・本実装を含まないと明記される
- 本実装は別high-risk計画として人の承認とcross-reviewを要することを明記し、引継ぎ事項・未決事項・判断ログ・検証/evidenceの期待値を記録する
- token値やsecretをdocs・logs・reviewへ記録せず、計画草案PR #242はreview後にmergeし、実成果物は承認後の別branch・別PRで作成してcross-reviewを完了する（#242のdocs branchを実成果物で上書きしない）
- 実成果物PRのcross-review完了がPhase 0完了条件であることが明記される
