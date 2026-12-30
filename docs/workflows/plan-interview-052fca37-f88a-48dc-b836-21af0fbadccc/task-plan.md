# Task plan

## ghapp-phase0-inventory

- summary: Phase 0: 認証経路・API操作・最小権限の棚卸し
- goal: 現行のgh/cross-review/monitor/orch/merge-gate等のGitHub認証経路とAPI操作を棚卸しし、repo scope・必須/拒否権限・個人/組織Installation境界・rate_limit/cache/cooldownの現状をdocs/diagramで確定する。
- next_action: リポジトリ内のgh呼び出し・gh_api_guard・cross-review/watch/monitor・orch/status・merge-gateの実装を確認し、API操作ごとの必要権限、対象repo/scope、認証主体、失敗時挙動、既存cooldown/cache/rate_limit対策、個人repoから組織repoのInstallation境界と禁止権限を一覧表とdiagramにまとめる。コードは実装せず、秘密値は記載しない。 現行 gh_api_guard.py が固定の指数backoffのみで Retry-After / x-ratelimit-reset を読まないこと、PR作成・git push・git fetch は App token の対象外とすることも棚卸しに含める。
- evidence artifact: [github-api-permissions-inventory.md](github-api-permissions-inventory.md)
- depends_on: なし
- status: docs / idle / ready
## ghapp-phase0-state-contract

- summary: Phase 0: 認証・token・停止・復旧状態機械とmonitor/@orch契約
- goal: GitHub App/Installation token brokerとGH_TOKEN境界、token期限前更新/期限切れ・再発行、token失効時の停止理由・復旧条件をmonitor/@orchが追跡できる状態機械diagramと表示追加項目をdocsで定義する。monitor/@orchのrate limit/cooldown停止・再開表示契約は先行計画のmonitor-rate-controlを正本として参照し、本タスクはApp認証・token状態に限定して重複定義しない。
- next_action: inventoryの権限・認証経路を入力に、token状態（valid/refreshing/expiring/expired/error）とGH_TOKEN境界、token失効時の停止（continue/paused/blocked/cancelled/done）・next_action必須化・停止理由・対象repo・次回再試行・人手復旧、PAT自動フォールバック禁止、cache/状態表示継続の遷移図とmonitor/@orchへの表示追加仕様を作成する。rate limit/cooldownの停止・再開契約は先にmonitor-rate-controlを正本として参照し、重複定義しない。
- evidence artifact: [github-app-token-state-contract.md](github-app-token-state-contract.md)
- depends_on: ghapp-phase0-inventory
- status: docs / idle / ready
## ghapp-phase0-rollout-matrix

- summary: Phase 0: 段階導入・検証・停止/ロールバックmatrix
- goal: 本実装前にt07 1repo dry-runから複数repo・組織repoへの段階導入のentry/exit/停止/ロールバック条件と、rate_limit/cache/cooldown・権限・identity・PR/review/label・秘密非漏えいの検証手順をmatrix化する。
- next_action: inventoryとstate-contractを入力に、t07 1repo dry-runから複数repo、組織repoの段階ごとのentry/exit/停止条件、rate_limit・secondary rate limit・cache/cooldown/retry-after維持、identity/installation/repo制限、PR一覧・metadata・review・label smoke、secret非漏えい、失敗時停止・人手復旧・明示PATロールバックの検証項目・fixture・期待結果・evidenceをverification matrixにまとめる。 先行decision-recordのGo/no-go gateとrelease boundaryに従い、Go判断前の実装や本番変更をentry条件に含めない。
- evidence artifact: [github-app-rollout-verification-matrix.md](github-app-rollout-verification-matrix.md)
- depends_on: ghapp-phase0-inventory, ghapp-phase0-state-contract
- status: docs / idle / ready
## ghapp-phase0-docs-pr

- summary: Phase 0: 統合docs・diagram・検証計画とworkflow docs PR
- goal: inventory・state-contract・rollout-matrixの成果物をdocs/**・diagram・summary・verification matrix・decision recordとして統合し、plan approve後の別branch・別PRでcross-review可能にし、Phase 0完了条件と別high-risk本実装計画への引継ぎを明示する（#242は計画草案のreview用で実成果物を載せない）。
- next_action: 先行3タスクの成果物を統合し、plan approve後に別branch（例: docs/ghapp-phase0-artifacts）・別PRでdocs/**・diagram・権限表・状態機械・段階導入matrix・decision record・secretを扱わない注意・Phase 0完了条件と本実装high-risk計画への引継ぎ/未決事項をまとめてcross-review待ちにする。#242のdocs branchは再利用しない（bin/agent-workflow-docs-prはOPEN PRのないbranchでのみ新規PRを作る）。
- depends_on: ghapp-phase0-inventory, ghapp-phase0-state-contract, ghapp-phase0-rollout-matrix
- status: docs / idle / ready
