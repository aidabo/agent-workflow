# Plan: task単位の詳細設計 gate

- plan_id: `orchestrator-task-detailed-design-gate`
- requirement_id: `requirement-orchestrator-task-detailed-design-gate`
- status: `draft`
- review: `pending`

## 目的

`@orch` がtaskを割り当てたあと、workerが詳細設計を作成・提出し、承認された設計から実装へ進むworkflowを追加する。現行の plan-level design と task-level detailed design を別のgateとして表し、設計、review、実装、test、PRの進行をmonitor/status/通知で追跡する。

## 現状と根拠

- `src/agent_workflow/status.py` の `PHASES` に `detailed_design` / `design_review` はなく、taskは`assigned`から`coding`へ進める。
- `docs/orchestrator-role.md` はworkerの「調査・設計・実装・test・PR作成」を一連の責務として記述するが、task stateで分けていない。
- assignment、task JSON、checkpoint、notification、monitor、dependency-aware assign、stale recoveryは既に存在し、stateの正本はtask JSONである。
- Ghost repository の [PR #211](https://github.com/aidabo/Ghost/pull/211) はproject共有チャットAPIを実装済みでcross-review approved、人のmerge待ち。レビュー済みPRをretroactiveに分割・変更しない。

## 要件から実装までのworkflow

```mermaid
flowchart LR
  I[要件確認] --> P[概要・システム設計]
  P --> E[外部設計]
  E --> T[依存関係付きtask分割]
  T --> A[人がtaskをassignment]
  A --> D[assigned workerが詳細設計]
  D --> R[Critic / Verifier review]
  R -->|approved exact hash| C[同じtaskでcoding]
  R -->|changes requested| D
  R -->|scope変更 / 未解決判断| H[needs_human]
  C --> V[test / PR / cross-review]
```

Plan-level designは対象システムと公開API/画面の契約まで定める。task-level detailed designは割当workerが具体的なmodule/data/API、変更境界、race/error/retry、test/evidenceを定める。

## State contract

- rollout後に `pipeline_managed: true` で作成されるtaskをすべてeligibleとし、作成時に `design_required: true` を明示して保存する。対象経路は `task-create`、`adopt`、`command_revision_create`、`command_planner_fixture` とする。rollout前の既存recordと `pipeline_managed` でないlegacy taskは対象外。taskの作成日時やplan stateから推測しない。
- task phaseに `detailed_design` と `design_review` を追加する。
- 両phaseでは `task_status: in_progress` を使い、workflow stageはそれぞれ `task_design` / `task_design_review` とする。全task生成経路で同じmappingを適用する。既存の `ready_for_review -> implementation_review` の推論を再利用せず、`_workflow_stage` とlifecycle docsに明示的なmappingを追加する。
- gateが有効なtaskの遷移は `ready → assigned → detailed_design → design_review → coding`。設計の差し戻しは `design_review → detailed_design`、未解決scope/decisionは `needs_human`。
- task JSONのversioned `design` objectに `status`、workspace-relative `artifact_path`、artifact `sha256`、`reviewed_sha256`、review status、findings、更新時刻を保存する。
- SHA-256は作業ツリーではなく提出commitのGit blob（`git show <submitted_head>:<artifact_path>`）のbytesから計算する。reviewerは同じcommit/blobを見ており、uncommitted editがapprovalを変えたり、gateをすり抜けたりしない。
- artifact pathはtask workspace内に限定し、secret scanと通常のsafe-path validationを適用する。
- Critic/Verifierのapprovalは `reviewed_sha256 == current sha256` のときだけ有効。artifact変更でapprovalを無効化し、coding開始時にもhashを再検証する。
- 既存taskで `design_required` がない場合はlegacy pathを維持する。bulk migrationはしない。
- controllerはassignment、artifact提出、review依頼、差し戻し、承認、human escalation、coding再開を冪等なevent/notificationとして記録する。

## Detailed design artifact

割当workerは `docs/workflows/<workflow-id>/tasks/<task-id>/design.md` をtask branchに作成する。最低限、goal/acceptance criteria、scope/non-goals、対象module、API/data contract、認可境界、concurrency/idempotency、error/retry/rollback、test/evidence、risks/assumptions/open questionsを記録する。T4でlow-risk用の簡潔なtemplateとhigh-risk用の追加項目（migration/security/API failure modes）を提供する。

workerは設計完了後にartifact pathとcommit/headをorchestratorへ提出する。orchestratorはCritic/Verifier reviewを追跡し、承認後は同じtask・同じbranchでcodingへ進める。再assignmentやstale recoveryでtaskまたはartifactを重複作成しない。

## Acceptance criteria

- `design_required: true` の新規pipeline taskは、詳細設計がmissing/pending/rejected/stale/hash mismatchのいずれかならcodingに進めない。
- rollout後の `pipeline_managed: true` task-create/adopt recordには `design_required: true` が設定され、legacy/non-pipeline recordにはgateを付けない。
- `detailed_design` / `design_review` のphaseは `task_status: in_progress` とし、workflow stageを`task_design` / `task_design_review`と表示する。implementation PR review表示と混同しない。
- 設計artifact pathがworkspace外、secretを含む、またはtask ID/hashと不一致なら提出を拒否する。
- Critic/Verifierがin-scope設計をapproveし、reviewed hashがcurrent hashと一致すると同じtaskでcodingを再開できる。
- artifact編集後はapprovalが無効になり、再reviewが必要。
- scope変更/open question/重大な判断は`needs_human`となり、monitor/status/通知に理由と次担当が表示される。
- retry、reassignment、stale recoveryは同じtask identityとartifactを保ち、重複task/notificationを作らない。
- `design_required`がない既存taskおよびlegacy taskの既存assignment/phase遷移は壊れない。
- monitorと`@orch task/status`でdetailed design、design review、changes requested、needs human、codingの区別と次の操作が分かる。

## Risks

- 詳細設計gateが小さなtaskを遅くする: risk別の短いtemplateを用意しつつ、gate自体は一貫させる。
- approvalが古い設計に残る: hash bindingとcoding開始時の再検証。
- worker停止・再割当で成果物が失われる: task JSON/checkpointへpath/hashを保存し同一identityを復元。
- task stateを増やすとmonitor表示が複雑になる: active taskのnext action/ownerを主表示し、詳細は`@orch task`に置く。
- concurrent state updatesが設計承認を上書きする:既存assignment lockとatomic writeを再利用し、競合・retry testsを追加する。

## Verification

- unit: phase/status遷移、design metadata schema、path/hash、安全検証、approval invalidation、coding gate。
- unit: `_workflow_stage` が新phaseを`task_design` / `task_design_review`へ写し、既存`implementation_review`を変えないこと。
- integration: assignment prompt、artifact submit、review approve/reject、human escalation、通知、retry、reassignment、stale recovery。
- monitor: 各design state、次担当、stale approvalをframe/data testで確認。
- compatibility:既存pipeline taskとlegacy taskのstate/assign regression。
- targeted + full `unittest`, `python3 cross-review/test_status.py`, `git diff --check`。

## Human boundary

人がplanを承認しtaskを割り当てる。割当後、scope内でopen questionがなく、Critic/Verifierが現行artifact hashをapproveした詳細設計はorchestratorがcodingへ進める。planのacceptance/scopeを変える場合や未解決の製品判断がある場合は自動で進めず、人へ通知する。
