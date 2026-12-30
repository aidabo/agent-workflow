# AI orchestrator phase計画

> **設計の歴史:** 今の動き（人の確認は計画の承認と PR のマージだけ、@orch の tick、自動承認の条件）は [workflow.md](workflow.md) の「自動化の約束」 を正本とする。

この文書は既存の`orchestrator-interview-workflow-plan.md`と`requirement-task-assignment-pipeline-plan.md`を置き換えず、AI sessionとprovider adapterの追加契約を定義する。既存のtask/plan CLI契約は後者、利用者向け手順はrunbookを正本とする。

## 目的

Phase 1〜5で、人がplan/taskを確認・承認し、agentへ明示assignする安全な実行基盤ができた。
次のAI Orchestrator Phaseでは、orchestrator sessionが要件をinterviewで明確化し、plan/taskのdraftを生成・検証する。
実行開始の承認境界は既存の`plan-approve`と`assign`に残す。

```mermaid
flowchart LR
  H[人: 要望] --> I[orchestrator session\ninterview / drilldown]
  I --> R[clarified requirement\nJSON + Markdown]
  R --> P[planner adapter\nplan/task draft]
  P --> C[Critic\n不足・矛盾・リスク]
  C -->|修正| P
  C --> V[Verifier\n完了条件・test/evidence]
  V -->|人が確認| A[plan-approve]
  A --> S[assign]
  S --> W[work session]
  W --> E[test / PR / cross-review]
  E -->|verification failed| X[revision-create]
  X --> S
```

## session責務

### orchestrator sessionの責務

- interviewを始める前に、対象workspaceのgit/source構成、`docs/**`の一覧・見出し、既存のrequirement/plan/task状態を読み取る
- preflightのgit、docs、source、workflow stateをread-onlyの現在情報として扱い、欠落・矛盾・未解決質問を推測で補わない
- plan approve、task assign、実装、merge、PR操作、workflow stateの書き換えをagentが勝手に行わず、人の承認境界を維持する。人のplan approve後、`AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS`が設定されたruntimeだけ、agent起動時またはmonitor巡回でcontrollerがtask notificationを自動配送できる。未設定時は人が`@orch assign`を実行する。
- 背景、利用者、困りごと、期待結果、対象外、制約、完了条件を一問ずつ確認する
- 曖昧な点を`open_questions`として残す
- 仮定と人の承認状態を保存する
- 会話ログを正本にせず、clarified requirement artifactを正本にする

### planner／critic／verifier

- planner: clarified requirementからplan/taskのdraftを生成する
- critic: scope漏れ、循環依存、過大task、危険な仮定を指摘する
- verifier: acceptance criteria、test/evidence、revision条件を検証する
- いずれもtaskを実行せず、paneへ入力せず、assignしない

### provider role routingとprovider数

`orchestrator run`の基本単位は1 providerである。providerを増やす場合は、operationごとに役割を分ける。

| operation | 標準構成 | 目的 |
|---|---|---|
| `interview` | primary 1つ | 要件を一貫した質問順で明確化する |
| `plan` | primary 1つ | clarified requirementからdraftを作る |
| `critic` | 2〜3 providerを並列 | scope漏れ、矛盾、危険な仮定を別視点で検出する |
| `verifier` | 1〜2 provider | acceptance criteriaとtest/evidenceの実行可能性を確認する |

複数providerのresultは`orchestrator fanout`でprovider名・operation・request head（preflightの`git.head`）を付けたfindings schemaへ集約する。resultが一致しない、providerが失敗する、workspaceのHEADが変わる場合は`needs_human`へ止め、findingsを直接taskやassignへ進めない。単純な多数決で要件や安全条件を上書きせず、並列実行はread-only reviewに限り、同じstateやproduct codeを同時に書き換えない。

## clarified requirementのschema

保存先: `<state-root>/requirements/<requirement_id>.json`

```json
{
  "requirement_id": "req-20261128-example",
  "status": "clarified",
  "risk_level": "medium",
  "background": "なぜ必要か",
  "users": ["利用者"],
  "problem": "現在の困りごと",
  "desired_outcome": "成功した状態",
  "scope": ["対象"],
  "non_goals": ["対象外"],
  "constraints": ["既存仕様・権限・互換性"],
  "acceptance_criteria": ["実行して確認できる条件"],
  "open_questions": [],
  "assumptions": [],
  "interview": {
    "mode": "targeted",
    "round": 2,
    "completed_at": "2026-11-28T00:00:00+00:00"
  },
  "created_at": "2026-11-28T00:00:00+00:00",
  "updated_at": "2026-11-28T00:00:00+00:00"
}
```

`desired_outcome`と`risk_level`は既存のinterview/runbook語彙に合わせる。plan JSONのusers/scope/acceptance criteriaは、このartifactから転記し、`requirement_id`も保持する。
`acceptance_criteria`が空、または`open_questions`が残る場合は`needs_clarification`、両方が満たされる場合は`clarified`になる。`round`は1以上で、未完了interviewには`completed_at`を付けない。

secret、token、password、pane入力、LLM会話全文は保存しない。既存のsafe ID、secret拒否、atomic write、0700/0600を再利用する。

## adapter境界

planner adapterは次の入力・出力だけを扱う。

```text
input:  clarified requirement JSON
output: plan draft + task drafts + assumptions + critic/verifier findings
```

provider（Codex、Claude、DeepSeek等）をstatus CLIへ直接埋め込まない。provider障害時はdraft生成を中断し、既存taskを変更しない。

Phase 7のadapter runnerは、provider固有wrapperを設定から実行する。runnerはworkspace preflightと入力JSONを次のrequestとしてstdinへ渡す。

```json
{
  "schema_version": 1,
  "operation": "interview|plan|critic|verifier",
  "provider": "claude",
  "preflight": {"schema_version": 1, "...": "workspace metadata"},
  "payload": {"...": "validated input"}
}
```

wrapperは`schema_version`、同じ`operation`、objectの`result`を持つJSONをstdoutへ返す。runnerは次を検証する。

- shellを経由しないprovider command実行
- timeout
- 入力pathと`--state-root`で指定したstateのpreflight反映（state root自体のpath検査は行わない）
- responseのschema
- payload、preflight、responseに含まれるsecret

`--output`を指定した場合は、検証済みresponseの`result`だけをworkspace内の0600 JSONへatomic writeする。request全体、preflight、providerのstdout/stderrログは保存しない。このresultを`requirement-interview --input`へ渡して要件artifact化できる。

provider command自体、認証情報、会話全文はstateへ保存しない。commandは環境変数を引き継ぐため、provider configは信頼できるworkspaceに限定する。

## workspace preflight

`workspace-inspect`はorchestratorの要件確認・task企画前に実行する読み取り専用のpreflightである。

- gitのbranch、HEAD、dirty状態を確認する
- workspace直下のsource directoryと主要manifestを確認する
- `docs/**`の相対path、サイズ、Markdown見出しを確認する（本文は出力しない）
- 既存のrequirement/plan/taskをstatus別の件数で確認する
- `.git`、`.agent-workflow`、`node_modules`、build成果物、hidden directoryは走査しない
- docs pathはworkspace内に限定し、一覧が大きい場合は上限とwarningを返す

この結果はproviderへ渡す前提情報であり、state・product code・taskを変更しない。secretや会話全文をpreflight artifactとして保存しない。
出力の`schema_version`は1から始め、provider adapterが互換性を判断できるよう、キー構造を変更するときはversionを上げる。

## 承認・安全境界

- **既存**: `open_questions`が残る場合、orchestratorは勝手に仮定を確定しない
- **既存**: `plan-approve`は`ai_review.status=approved`でないplan-review済みplanを拒否する。`ai_review`がないlegacy planは後方互換で許可する。
- **実装済み**: `plan-approve`はplanの`requirement_id`を辿り、未解決の`open_questions`とCritic/Verifier findingsが残る場合に拒否する
- **既存**: plan-approveは人の明示操作
- **既存**: pipeline管理taskのassignはapproved planの未着手taskだけに限定される。legacy taskは既存互換のためplan承認なしでもassignできる
- **既存**: paneへの強制入力、自動merge、自動deployは対象外
- **既存**: verification failedは元taskを上書きせず`revision-create`へ渡す
- **実装済み**: `revision-create`はrevision taskを`revision_review=pending`で作成し、`revision-review`でCritic/Verifier findingsを解消してapprovedにするまでassign/assign-readyを拒否する。approved planを再承認する流れにはせず、revision task単位で再検証する。

## 実装段階

1. workspace/source/docs preflight（実装済み: `workspace-inspect`）
2. requirement artifactの保存・検証CLI（実装済み）
3. orchestrator sessionからartifactを作るprovider非依存の回答入口（実装済み: `requirement-interview`。interactive interviewは`orchestrator run interview --interactive`）
4. planner adapterのprovider非依存fixture（実装済み）
5. Critic/Verifierの結果をplanへ保存（実装済み: plan-review）
6. plan/task review後に既存approve/assignへ接続（実装済み: plan-review gate）
7. provider adapter runner（実装済み: `bin/agent-workflow orchestrator run`。provider wrapper設定は外部command）
8. provider-neutral interactive interview session（実装済み: `--interactive`。回答はresultへ渡し、会話全文は保存しない）
9. 実provider wrapperの標準設定・providerごとのstructured output adapter（実装済み: `bin/agent-provider`、設定例は`docs/provider-wrappers.md`）
10. provider role routingと複数critic/verifierのfindings集約（実装済み: `orchestrator fanout`。interview/planのprimaryは1つ、review operationだけ複数化）
11. fanout findingsのplan-review接続（実装済み: `plan-review-import`。自動approve/assignはしない）
12. 依存関係付きtaskの並列assign（実装済み: `assign-ready`。空きworker数まで割り当て、依存未完了taskは待機）
13. 同一目的のexecution context再利用と完了branch/worktree cleanup（実装済み: taskの`purpose_key`継承、assign時の一意context継承、`branch-cleanup` dry-run/明示apply）
14. agent launcherから承認済みready taskを自動assign（実装済み: `agent`起動時に`assign-ready`を実行。plan approve/task create/monitor起動は自動化しない）

完了条件は、fixture入力から同じplan/task draftが再現でき、secretが保存されず、open questionや未解決findingがある場合にpipeline taskのapprove/assignまで進まず、同一目的の後続taskが既存execution contextを再利用でき、目的系列完了後に安全なcleanup候補をdry-run確認できることである。Critic/plannerの反復は上限を持ち、上限到達や未解決findingは`needs_human`で停止する。
