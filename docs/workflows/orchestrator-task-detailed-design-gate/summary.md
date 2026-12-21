# Workflow summary: task単位の詳細設計 gate

- requirement: `requirement-orchestrator-task-detailed-design-gate` (clarified)
- plan: `orchestrator-task-detailed-design-gate` (draft)

## 背景

現在の `@orch` は要件、plan、task、assignment、test、PR、cross-reviewを追跡する。一方、assignment後にworkerが詳細設計と実装を続けて行ってもtask stateに区別がなく、設計成果物やreview結果もmonitorに出ない。今回のproject共有チャット（[Ghost PR #211](https://github.com/aidabo/Ghost/pull/211)）では、同時投稿の保存契約は決まったが、`@member`、AI応答の同時実行、Redisの必要性をtask設計で確認する前に実装が進んだ。

## 期待する流れ

`要件 → 概要・システム設計 → 外部設計 → task分割 → 人がassignment → workerが詳細設計 → AI review → 実装 → test/PR/review`

`@orch` はtask、設計成果物、review済みhash、現在の担当者、次の操作を追跡・通知する。planやtaskのscope変更、open question、重大な設計判断は人へ戻す。

## 境界

- 新しく作る eligible pipeline task に `design_required: true` を記録し、詳細設計の承認前はcodingを拒否する。
- eligible taskはrollout後に作成/adoptされる`pipeline_managed: true` taskとし、既存recordとnon-pipeline taskは対象外とする。
- 詳細設計は割当workerがtaskのworktreeで作成し、最終的なtask PRに含める。
- 設計reviewはCritic/Verifierが行う。承認はartifact hashに結び付け、編集後は再reviewする。
- artifactは`docs/workflows/<workflow-id>/tasks/<task-id>/design.md`、hashは提出commitのGit blob bytesから計算する。
- 既存taskにfieldを遡及追加せず、fieldがないtaskは現在の動作を保つ。
- project chatの`@member`・通知、strict AI turn serialization、Redis採用はこのworkflow変更に含めず、個別のproduct design decisionにする。

## Tasks

1. `task-design-gate-state`: state transitions、`design_required`、artifact/hash validation、coding gate。
2. `task-design-handoff-review`: assignment prompt、設計提出、Critic/Verifier review、修正依頼、通知。
3. `task-design-monitor`: monitor/statusで設計state、review hash、blocker、次担当を表示。
4. `task-design-integration-tests-docs`: integration/regression testsとrunbook/role/architecture/usage docs。

T1がstate contractを定義した後、T2とT3を並列に進める。T4はT1〜T3の後。
