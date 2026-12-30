# Workflow artifact lifecycle

状態: workflow state、summary/plan/taskのdocs artifact、専用worktreeのdocs PR、cross-review結果の自動取込、plan approve時のdocs PR merge gate、stale plan-work recoveryを提供する。計画task完了後はmonitor/controllerがdocs PRを作成・更新し、review結果を現行PR headごとにplanへ同期する。実装taskの自動配送だけがruntime設定に依存する。

## 目的

interview後の判断と成果物を、workflow stateだけでなく対象repositoryの`docs/**`へ集約する。
利用者がmonitorとagent paneのどちらを見ても、現在の段階、担当、次の操作、完了条件を確認できるようにする。

## 利用者が行う操作

interview以降の通常フローで人が入力するmutation入口は次の2つに限定する。既存の`@orch plan`、`@orch assign`、`@orch explain-video`は廃止せず、手動運用・例外対応・別用途の内部CLIとして残す。

```text
@orch interview
@orch plan approve <plan-id>
```

interview中は自然文で回答する。summaryをagentが提示したら人が確認し、確認後にorchestratorがplanとtask草案を作成する。
taskの作成、plan review、review import、実装taskのassignはorchestratorが進める。

## 成果物フォルダ

summary確認後、対象repositoryの`docs/workflows/<workflow-id>/`を作成する。summary・plan・task-plan・verification-matrixを同じworkflow folderへ集約し、workflow単位で1つのdocs PRとreview stateをmanifestへ記録する。
`workflow-id`はrequirementまたはplanの安全なIDを使い、同じworkflowでは同じフォルダを再利用する。

```text
docs/workflows/<workflow-id>/
├── summary.md
├── plan.md
├── task-plan.md
├── verification-matrix.md
├── review/
│   ├── claude.md
│   ├── deepseek.md
│   └── codex.md
└── workflow.json
```

`workflow.json`は次の関係を記録する。

- workflow id、requirement id、plan id
- summary、plan、task-plan、verification-matrixの相対path
- review provider、review status、finding、reviewed head
- docs PR、実装task、実装PR、merge state
- 現在のstage、担当、次の操作、完了条件

最小例（pathは対象repository rootからの相対path）:

```json
{
  "workflow_id": "plan-interview-abc123",
  "requirement_id": "interview-abc123",
  "plan_id": "plan-interview-abc123",
  "stage": "plan_review",
  "owner": "codex",
  "artifacts": {
    "summary": "summary.md",
    "plan": "plan.md",
    "task_plan": "task-plan.md",
    "verification_matrix": "verification-matrix.md",
    "reviews": ["review/claude.md", "review/deepseek.md"]
  },
  "docs_pr": null,
  "implementation_tasks": [],
  "next_action": "review結果を待つ",
  "human_gate": "plan approve"
}
```

`workflow.json`は対象workspaceの`<workspace>/.agent-workflow/state/`を正本とする派生スナップショットである。controllerが再生成し、利用者やagentが手編集しない。`stage`は保存された状態を置き換えず、`plan.status`、requirement confirmation、taskの`phase`/`state`/`task_status`、docs PRのmerge stateから導出する。再生成時にstateと異なる値を残さない。

task草案を作成した時点ではworkflow artifactを対象repositoryへ書き込まない。plan-work draft task完了後、monitor/controllerがtaskの`repo`と`repo_dir`から対象を一意に確認し、専用docs worktree内へmaterializeする。複数repository、metadata不足、対象path不正の場合はtaskを保持したままplanを`needs_human`にし、理由をmonitorへ表示する。通常worktreeへ生成物を置かず、docs PR開始条件（clean worktree）を保つ。

docs PRを作る場合は、workflow stateを持つworkspaceから次を実行する。対象repositoryのmain worktreeを変更せず、同じrepositoryの隣にworkflow専用worktreeを作成する。

```text
bin/agent-workflow-docs-pr \
  --workspace <workflow-workspace> \
  --plan-id <plan-id> \
  --target-repo <repository-worktree>
```

このcommandは対象repoがcleanで、`origin/<base-branch>`が取得済みであることを確認し、成果物をmaterializeしてdocs branchをpushし、既存の`bin/agent-pr-create`でPRを作成する。PR番号とURLは生成後の`workflow.json`へ記録する。対象repoがdirty、pathが安全でない、または既存workflow worktreeのbranchが異なる場合は停止する。dirty停止時はmonitor/@orchに対象repo、現在branch、dirty file、作成予定のdocs worktree/branch、再開commandを自動表示する。`--dry-run`でworktreeとbranchだけを確認できる。monitor/controllerはplan-work draft完了後に実行し、修正後は`--force`で同じdocs PRを更新する。

実行には`gh`の認証と`CROSS_REVIEW_AGENT`（`claude`、`codex`、`deepseek`のいずれか）が必要である。既存の同じdocs branchにopen PRがある場合はPRを再作成せず、そのPR情報をmanifestへ記録する。closed PRやbase branchと同じdocs branchは停止する。既定のworktreeは`<repository>-workflow-<plan-id>`で、対象workspaceの配下に作成される。

成果物のMarkdownは初回生成時に作成し、既存ファイルは`--force`なしでは保持する。`workflow.json`はcanonical stateから毎回再生成し、標準artifact keyは常に固定pathへ戻す。`architecture`などの追加artifact keyとdocs PR情報は保持するが、標準keyを上書きできない。`--force`はMarkdownを上書きし、壊れたまたはobjectでない`workflow.json`を置き換える（その場合、読み取れないmanifestの連携情報は復元できない）。task planの`depends_on`とsummaryのreview statusもcanonical stateから再生成する。

実装PRのコードは各taskが担当するsource pathを変更する。成果物フォルダはworkflowの共通証跡として使い、すべての実装コードをdocsへ移さない。

## 自動reviewと人の境界

summary確認後のsummary docs、plan/task docsは必ず同じworkflow docs PRとして作成する。docs PRをClaude、DeepSeek、Codexがcross-reviewする。controllerは現行headに対する全reviewerのreportが揃ってから判定を`plan.ai_review`へ取り込む。新headのreportが揃うまではpendingとし、前headの判定を再利用しない。指摘があればplan-work reviewを割り当て、修正後は同じdocs PRを更新して再レビューする。既定の`auto_plan_to_assign: false`では、全員APPROVE後に人がdocs PRをmergeしてplanをapproveする。明示的に`auto_plan_to_assign: true`を設定した場合は、現行HEADの全員APPROVE・findingsなし・low/medium riskなどのgateを満たすとcontrollerがplanをapproveでき、docs PRがOPENのまま残る場合がある。review未完了またはCHANGES_REQUESTEDのままdocs PRがMERGEDされた場合は`needs_human`として停止し、mergeだけを理由にapprovedへ進めない。
reviewが終わるまで人へ`@orch plan approve`を提示しない。

### statusの流れとreview recovery

`plan.status`、`plan.ai_review.status`、docs PR stateは別々に更新される。monitorの`NEEDS YOU`は操作案内の表示で、plan statusは通常`draft`のまま残る。

```mermaid
flowchart TD
  D[plan.status=draft] --> W[plan-workでsummary/plan/task docsを準備]
  W --> O[docs PR state=OPEN]
  O --> P[ai_review.status=pending<br/>label=workflow:review-pending<br/>現行HEADのreport待ち]
  P -->|headが変わる| P
  P -->|全reviewer APPROVE| A[ai_review.status=approved<br/>label=workflow:approved]
  P -->|全report完了・COMMENTあり| C[ai_review.status=needs_human<br/>cross_review_status=reviewed<br/>label=workflow:reviewed<br/>人の判断待ち]
  P -->|COMMENTあり・S3の条件を満たす| A
  P -->|CHANGES_REQUESTED| F[plan-work follow-up task<br/>label=workflow:changes-requested]
  F -->|同じPRの新HEAD| P
  P -->|review完了前にdocs PRがMERGED| H[ai_review.status=needs_human<br/>cross_review_status=pending<br/>plan.status=draft]
  P -->|review上限・判定不能| H
  H --> S["@orch summary --plan-id plan-id<br/>head・missing reviewers・promptを確認"]
  S --> R[merged HEADをread-only review<br/>monitor iまたはprompt貼付]
  R --> Y[review metadataをworkflow-review-syncで同期]
  Y -->|全員APPROVE・reviewed_head一致| A
  Y -->|report不足/指摘あり| H
  Y -->|全report完了・COMMENTあり| C
  A --> G{auto_plan_to_assign=true?}
  G -->|no| M[人がdocs PRをmerge]
  M --> HP[agent-status plan-approve --plan-id PLAN_ID]
  G -->|yes| RISK{risk low/medium?}
  RISK -->|yes| AP[controllerがplan approve]
  RISK -->|no: high/unknown| RH[ai_review.status=needs_human<br/>cross_review_status=approved<br/>plan.status=draft<br/>blocked.retryable=false]
  RH --> HR[人がrisk/必要なGo判断を確認]
  HR -->|PRがOPEN| HM[人がdocs PRをmerge]
  HR -->|PRがMERGED| HPR[agent-status plan-review --review-status approved --clear-findings]
  HM -->|PRがMERGED| HPR
  HPR --> HPA[agent-status plan-approve --plan-id PLAN_ID]
  AP --> READY[approved planのtaskがready]
  HP --> READY
  HPA --> READY
  C --> HC[人がCOMMENT/findingを確認]
  HC -->|修正| F
  HC -->|承認可能| HA[人がdocs PRをmerge]
  HA --> HPR2[agent-status plan-review --review-status approved --clear-findings]
  HPR2 --> HAP[agent-status plan-approve --plan-id PLAN_ID]
  HAP --> READY
```

cross-reviewの結果labelはPRに同期される。`workflow:review-pending`は現行HEADのreport待ち、`workflow:changes-requested`は指摘対応中、`workflow:reviewed`（橙）は全report完了だがCOMMENTがあり人の判断待ち、`workflow:approved`は現行HEADを全reviewerが承認、`workflow:needs-you`はreview上限などで人の判断待ちを示す。labelはreview状態の案内であり、GitHubのmerge protectionではない。特に`workflow:approved`だけでplanのrisk gateが済んだことにはならない。`auto_plan_to_assign: true`でhigh/unknown riskならplanは`draft` / `needs_human`のまま停止し、人のrisk確認が必要である。PRがOPENなら先にmergeし、MERGEDを確認後にplan-reviewとplan-approveを続けて実行する。PR上のlabelが`workflow:review-pending`または`workflow:changes-requested`ならreview完了前のmergeを避ける。PR labelとplan状態は別の情報源なので、merge前にmonitorと表の`plan.status` / `ai_review.status`を確認する。

代表的なfieldの組み合わせは次の通り。`workflow_automation.blocked.retryable`はblockがある状態でのみ示す。

| 状況 | docs PR | `plan.status` | `ai_review.status` | `cross_review_status` | `blocked.retryable` | label / 次の操作 |
|---|---|---|---|---|---|---|
| 現行HEADのreview待ち | OPEN | `draft` | `pending` | `pending` | blockなし | `workflow:review-pending`。reportを待つ |
| 指摘対応待ち | OPEN | `draft` | `changes_requested` | `changes_requested` | blockなし | `workflow:changes-requested`。plan-workで直し同じPRの新HEADを再review |
| COMMENTを含む全report完了・S3の条件を満たす（auto_plan_to_assign・risk low/medium・APPROVE/COMMENTだけで止める指摘なし・automation.disabledなし） | OPEN | `draft` | `approved` | `reviewed` | blockなし | 自動承認の流れへ進む（docs/workflow.md） |
| COMMENTを含む全report完了 | OPEN | `draft` | `needs_human` | `reviewed` | `false` | `workflow:reviewed`。COMMENTを確認し、PRがOPENなら先にmerge。MERGEDを確認して`agent-status plan-review --plan-id PLAN_ID --review-status approved --clear-findings`、続けて`agent-status plan-approve --plan-id PLAN_ID` |
| review不足のままmerge | MERGED | `draft` | `needs_human` | 通常`pending` | `false` | PR labelは直前のcross-review状態を示す。`@orch summary --plan-id PLAN_ID`で不足reviewを確認、merged HEADをread-only reviewし`agent-status workflow-review-sync --plan-id PLAN_ID`。同期完了までapproveしない |
| MERGED後にCOMMENTを含む全report完了 | MERGED | `draft` | `needs_human` | `reviewed` | `false` | `workflow:reviewed`。人がCOMMENTを確認し`agent-status plan-review --plan-id PLAN_ID --review-status approved --clear-findings`、続けて`agent-status plan-approve --plan-id PLAN_ID` |
| all APPROVE・auto無効 | OPEN→MERGED | `draft`→`approved` | `approved` | `approved` | blockなし | `workflow:approved`。人がmerge後に`agent-status plan-approve --plan-id PLAN_ID` |
| all APPROVE・auto有効・high/unknown risk | OPENまたはMERGED | `draft` | `needs_human` | `approved` | `false` | labelは`workflow:approved`でもrisk gateは未通過。必要なPhase 0計測とGo判断を含め人がriskを確認する。OPENなら先にdocs PRをmergeし、MERGEDを確認後にrisk理由が`critic_findings`に記録されている場合は`--clear-findings`付きで`agent-status plan-review --plan-id PLAN_ID --review-status approved`、続けてplan-approve |

現在`@orch Ixx-Pnn review again`の直接commandはない。`Ixx-Pnn`はmonitorの表示IDであり、操作には完全なplan IDを使う。`@orch summary --plan-id <full-plan-id>`は読み取り専用で、reviewを起動したり`needs_human`を解除したりしない。現行の手動復旧は、monitor詳細の不足review promptを使う。missing reviewerが1人で対応paneが一意にidleなら`i`メニューから選択して送信できる。それ以外はpromptをreviewer paneへ手動で貼る。reviewerはmerged HEADを読み取り専用で確認し、結果はworkflow review syncへ取り込む。送信・report到着だけではstateは変わらず、現行headのreview metadata同期で再判定する。

`@orch review ack <event-id>`は完了したplan-work review returnを消費済みにするcommandであり、docs PRのcross-reviewを再実行したり、`plan.ai_review`を承認したりする操作ではない。`workflow-pipeline-advance --retry`もretryable blockだけが対象で、merge済みPRの未完了review blockはretryで解除しない。

monitorはdocs PRのmerge状態に関係なく、plan操作待ちを`現在: 人:内容確認→approve | 計画=<title> (<id>)`として表示する。次操作はlabel内の`人:`／`agent:`で示す。titleを先頭に置き、計画IDを後ろに残す。titleは表示幅に合わせて省略する。`agent-status plan-approve`は対象workflowのdocs PRをGitHubで再確認し、product repoまたは決定的なworkflow専用worktreeのmanifestを使って確認する。人が実行する通常のapproveはPR未mergeなら拒否し、明示設定された自動approveはlow/medium riskなどのgateを満たせばOPENのPRでも進める。PR URLがmanifestにある場合はそのURLを使って対象repositoryを固定する。未merge状態は`workflow-artifacts`で確認する。

```text
現在: 人:内容確認→approve | 計画=<title> (<plan-id>)
```

docs PR未merge時（monitorの現在行はplan操作labelのまま）:

```text
現在: 人:内容確認→approve | 計画=<title> (<plan-id>)（未mergeなら`plan-approve`が拒否）
```

plan approve後、pipeline implementation taskがreadyになる。既定の手動経路ではdocs PR mergeと人のplan approveが必要。`auto_plan_to_assign: true`の自動経路はrequired review・risk gateを満たすlow/medium-risk planをcontrollerがapproveし、docs PRはOPENのままでもよい。controller経由のapproveは`auto_assign.state=waiting_for_idle_pane`を返し、monitorが次の巡回で一意にidleなprovider paneを確認してからassign-readyを実行する。自動assignが無効ならmonitorに`@orch assign <task-id> <agent>`を表示し、人がassignする。

既存の`phase`/`task_status`との対応は次の通りである。

| stage | phase / task_status |
|---|---|
| `summary_human_review` | requirement `awaiting_confirmation` |
| `plan_draft` | `docs` / `in_progress` または `ready` |
| `plan_review` | `docs_review` / `in_progress` または `ready_for_review` |
| `plan_human_review` | `docs_human_review` / `ready_for_review` |
| `implementation_assign` | approved plan / task `ready` |
| `implementation` | `assigned`・`coding`・`test` / `in_progress` |
| `implementation_review` | `code_review` / `ready_for_review` |
| `code_human_review` | `code_human_review` / `ready_for_review` |
| `done` | `done` / `done` |

`needs_human`、provider error、review limit、task state矛盾、repository/branch不一致は自動で先へ進めず、理由と担当をmonitorへ表示する。repository/worktree起因の場合は、対象repo、現在branch、dirty file、予定worktree/branch、再開commandまで表示し、人が別paneで調査しなくても復旧手順を判断できるようにする。

## stageと表示契約

| stage | monitorの現在表示 | 次の操作 | 完了条件 |
|---|---|---|---|
| `interview` | summary作成中 | 自然文で回答 | summaryが確認待ちになる |
| `summary_human_review` | summary確認待ち | summaryを確認・修正 | 人がsummaryを確認する |
| `plan_draft` | plan/task草案作成中 | agentの完了を待つ | docs成果物が揃う |
| `plan_review` | plan/task review中 | review完了を待つ | provider reviewが完了する |
| `plan_human_review` | plan操作label表示（docs PR merge状態は別確認） | `workflow-artifacts`でdocs PRを確認し、条件に応じてmerge・`@orch plan approve` | 手動経路ではdocs PR mergeとplan承認、自動経路ではcontroller承認が完了する |
| `implementation_assign` | 実装task割当待ち | 設定時: 空きagentを待つ／未設定時: `@orch assign` | task notificationが配送される |
| `implementation` | 実装中 | agentのPRを待つ | test・PR・reviewが揃う |
| `implementation_review` | 実装PR review中 | review完了を待つ | review結果が揃う |
| `code_human_review` | merge判断待ち | PRを確認・merge | PRがmergeされる |
| `done` | workflow完了 | 次のworkflowへ | task/PRの完了記録が揃う |

現在行は表より先に表示する。表は詳細確認用とし、計画欄にはplan id、担当、状態、review、task数、次の操作を表示する。実装欄にはtask id、担当、state、次のステップ、待機理由を表示する。`stage`はこの現在行用の表示ラベルであり、state rootの正本recordではない。導出は`needs_human`・矛盾・停止状態を最優先し、次に実行中、割当待ち、plan操作、完了の順で行う。

## 完了と再開

agentは同じtask idで`begin`、`heartbeat`、`test`、`checkpoint`、`end`を更新する。plan-work taskの`end`後、orchestratorはdocs成果物とreview結果を確認し、未解決なら同じworkflow folderへ戻す。

同じworkflowの再レビューでは、同じ成果物フォルダとworkflow idを再利用する。新しいtaskやPRを作る場合も`workflow.json`へ追加し、元のdocs PRと実装PRの関係を失わない。
