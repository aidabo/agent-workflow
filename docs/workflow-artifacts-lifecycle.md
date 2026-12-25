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

summary確認後のsummary docs、plan/task docsは必ず同じworkflow docs PRとして作成する。docs PRをClaude、DeepSeek、Codexがcross-reviewする。controllerは現行headに対する全reviewerのreportが揃ってから判定を`plan.ai_review`へ取り込む。新headのreportが揃うまではpendingとし、前headの判定を再利用しない。指摘があればplan-work reviewを割り当て、修正後は同じdocs PRを更新して再レビューする。全員APPROVE後もdocs PRのmergeとplan approveは人が行う。review未完了またはCHANGES_REQUESTEDのままdocs PRがMERGEDされた場合は`needs_human`として停止し、mergeだけを理由にapprovedへ進めない。
reviewが終わるまで人へ`@orch plan approve`を提示しない。

monitorはdocs PRのmerge状態に関係なく、plan操作待ちを`現在: 人:内容確認→approve | 計画=<title> (<id>)`として表示する。次操作はlabel内の`人:`／`agent:`で示す。titleを先頭に置き、計画IDを後ろに残す。titleは表示幅に合わせて省略する。`agent-status plan-approve`は対象workflowのdocs PRをGitHubで再確認し、product repoまたは決定的なworkflow専用worktreeのmanifestを使って、未mergeなら承認を拒否する。PR URLがmanifestにある場合はそのURLを使って対象repositoryを固定する。未merge状態は`workflow-artifacts`で確認する。

```text
現在: 人:内容確認→approve | 計画=<title> (<plan-id>)
```

docs PR未merge時（monitorの現在行はplan操作labelのまま）:

```text
現在: 人:内容確認→approve | 計画=<title> (<plan-id>)（未mergeなら`plan-approve`が拒否）
```

人のplan approve後、pipeline implementation taskがreadyになる。controller経由のapproveで`AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS`が設定されている場合だけ、空きprovider paneへのassign-readyを自動実行する。自動assignの失敗はplan承認を戻さず、`auto_assign.state=needs_human`としてmonitorへ渡す。設定がない場合はmonitorに`@orch assign <task-id> <agent>`を表示し、人がassignする。実装taskはdocs PR mergeとplan approveの両方が完了するまでassignしない。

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
| `plan_human_review` | plan操作label表示（docs PR merge状態は別確認） | `workflow-artifacts`でdocs PRを確認・merge後に`@orch plan approve` | docs PR mergeとplan承認が完了する |
| `implementation_assign` | 実装task割当待ち | 設定時: 空きagentを待つ／未設定時: `@orch assign` | task notificationが配送される |
| `implementation` | 実装中 | agentのPRを待つ | test・PR・reviewが揃う |
| `implementation_review` | 実装PR review中 | review完了を待つ | review結果が揃う |
| `code_human_review` | merge判断待ち | PRを確認・merge | PRがmergeされる |
| `done` | workflow完了 | 次のworkflowへ | task/PRの完了記録が揃う |

現在行は表より先に表示する。表は詳細確認用とし、計画欄にはplan id、担当、状態、review、task数、次の操作を表示する。実装欄にはtask id、担当、state、次のステップ、待機理由を表示する。`stage`はこの現在行用の表示ラベルであり、state rootの正本recordではない。導出は`needs_human`・矛盾・停止状態を最優先し、次に実行中、割当待ち、plan操作、完了の順で行う。

## 完了と再開

agentは同じtask idで`begin`、`heartbeat`、`test`、`checkpoint`、`end`を更新する。plan-work taskの`end`後、orchestratorはdocs成果物とreview結果を確認し、未解決なら同じworkflow folderへ戻す。

同じworkflowの再レビューでは、同じ成果物フォルダとworkflow idを再利用する。新しいtaskやPRを作る場合も`workflow.json`へ追加し、元のdocs PRと実装PRの関係を失わない。
