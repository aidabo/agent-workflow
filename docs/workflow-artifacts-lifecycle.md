# Workflow artifact lifecycle

## 目的

interview後の判断と成果物を、workflow stateだけでなく対象repositoryの`docs/**`へ集約する。
利用者がmonitorとagent paneのどちらを見ても、現在の段階、担当、次の操作、完了条件を確認できるようにする。

## 利用者が行う操作

利用者向けのmutation入口は次の2つに限定する。

```text
@orch interview
@orch plan approve <plan-id>
```

interview中は自然文で回答する。summaryをagentが提示したら人が確認し、確認後にorchestratorがplanとtask草案を作成する。
taskの作成、plan review、review import、実装taskのassignはorchestratorが進める。

## 成果物フォルダ

summary確認後、対象repositoryの`docs/workflows/<workflow-id>/`を作成する。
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

実装PRのコードは各taskが担当するsource pathを変更する。成果物フォルダはworkflowの共通証跡として使い、すべての実装コードをdocsへ移さない。

## 自動reviewと人の境界

summary確認後のplan/task docsはdocs PRとして作成する。docs PRをClaude、DeepSeek、Codexがcross-reviewし、指摘があればplan-work taskへ戻して修正する。
reviewが終わるまで人へ`@orch plan approve`を提示しない。

reviewが`approved`になった後だけ、monitorに次を表示する。

```text
現在: plan確認待ち | plan=<plan-id> | 担当=人 | 次=@orch plan approve <plan-id>
```

人のplan approve後、pipeline implementation taskがreadyになり、空きprovider paneへ自動assignする。
実装taskはplan approve前にassignしない。

`needs_human`、provider error、review limit、task state矛盾、repository/branch不一致は自動で先へ進めず、理由と担当をmonitorへ表示する。

## stageと表示契約

| stage | monitorの現在表示 | 次の操作 | 完了条件 |
|---|---|---|---|
| `interview` | summary作成中 | 自然文で回答 | summaryが確認待ちになる |
| `summary_human_review` | summary確認待ち | summaryを確認・修正 | 人がsummaryを確認する |
| `plan_draft` | plan/task草案作成中 | agentの完了を待つ | docs成果物が揃う |
| `plan_review` | plan/task review中 | review完了を待つ | provider reviewが完了する |
| `plan_human_review` | plan確認待ち | `@orch plan approve` | 人がplanを承認する |
| `implementation_assign` | 実装task割当待ち | 空きagentを待つ | task notificationが配送される |
| `implementation` | 実装中 | agentのPRを待つ | test・PR・reviewが揃う |
| `code_human_review` | merge判断待ち | PRを確認・merge | PRがmergeされる |

現在行は表より先に表示する。表は詳細確認用とし、計画欄にはplan id、担当、状態、review、task数、次の操作を表示する。実装欄にはtask id、担当、state、次のステップ、待機理由を表示する。

## 完了と再開

agentは同じtask idで`begin`、`heartbeat`、`test`、`checkpoint`、`end`を更新する。plan-work taskの`end`後、orchestratorはdocs成果物とreview結果を確認し、未解決なら同じworkflow folderへ戻す。

同じworkflowの再レビューでは、同じ成果物フォルダとworkflow idを再利用する。新しいtaskやPRを作る場合も`workflow.json`へ追加し、元のdocs PRと実装PRの関係を失わない。
