# Task plan

## task-design-gate-state

- summary: task-level design phaseとstate gateを追加
- goal: 詳細設計を承認したartifact hashに結び付け、`design_required: true` のtaskだけcoding開始をgateする。既存taskは従来どおり動かす。
- next_action: `status.py` のphase/status遷移、task-create/adopt、begin/coding gate、state validationを調査し、backward-compatibleなstate contractとunit testsを実装する。
- repo: aidabo/agent-workflow
- depends_on: []
- acceptance_criteria:
  - missing/pending/rejected/hash-mismatched designを持つeligible taskはcodingに進めない
  - eligibleはrollout後の`pipeline_managed: true` task-create/adoptで、既存record/non-pipeline taskは対象外
  - `detailed_design` / `design_review` はtask_status=`in_progress`、workflow stage=`task_design` / `task_design_review`
  - hashは提出commitのGit blob bytesで検証される
  - approved exact-hash designはcodingへ進める
  - artifact変更でapprovalがinvalidになる
  - pathはworkspace内に限定される
  - 既存task/legacy taskのstate互換を保つ

## task-design-handoff-review

- summary: workerの詳細設計提出とAI review orchestration
- goal: assignment後にworkerがtask-specific designを作り、Critic/Verifier reviewへ提出・修正・承認できる。scope変更/open questionはneeds_humanへ返す。
- next_action: T1のstate contractを確認後、assignment notification/promptとcontroller command/eventを調査し、submit/review/return/resumeを冪等に実装する。
- repo: aidabo/agent-workflow
- depends_on: [task-design-gate-state]
- acceptance_criteria:
  - assignment通知が詳細設計を最初の作業として明示する
  - 提出・review・修正・承認がtask identityとartifact hashに紐づく
  - stale recovery/retry/reassignmentで同じartifactを再利用する
  - 未解決scope/decisionは人へ理由付きで通知する
  - design artifact pathは`docs/workflows/<workflow-id>/tasks/<task-id>/design.md`

## task-design-monitor

- summary: monitorと@orch read viewへtask design状態を表示
- goal: 詳細設計の担当・artifact hash/review・blocker・次アクションを、既存task/PR情報を崩さず追跡可能にする。
- next_action: T1のstate contractからmonitor projectionと`@orch task/status`の表示経路を調査し、各design stateをframe/data test付きで表示する。
- repo: aidabo/agent-workflow
- depends_on: [task-design-gate-state]
- acceptance_criteria:
  - detailed_design、design_review、changes_requested、needs_human、codingを区別する
  - 次に動くworker/reviewer/humanとnext actionを表示する
  - artifact hashが変わったapprovalを有効表示しない
  - design review状態をimplementation PR review状態と混同しない

## task-design-integration-tests-docs

- summary: detailed design lifecycleの統合テストと運用docs
- goal: lifecycleの安全境界、復帰、互換性をintegration testで固定し、role/runbook/architecture/usageを実装に合わせる。
- next_action: T1〜T3の実装とstate contractを確認し、retry、reassignment、stale recovery、hash invalidation、human escalation、legacy compatibilityをend-to-endで検証する。
- repo: aidabo/agent-workflow
- depends_on: [task-design-gate-state, task-design-handoff-review, task-design-monitor]
- acceptance_criteria:
  - 設計提出からcoding gate解除までをintegration testで確認する
  - rejection/human stop/retry/reassignment/stale recoveryを確認する
  - existing taskとlegacy taskにregressionがない
  - docsの遷移・human boundary・通知説明が実装と一致する
  - low-risk/high-riskのdetailed design template例が含まれる
