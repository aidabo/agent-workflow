# agent-workflow

`11-agent-workflow`は、特定の製品やworkspaceに固定されない、一般的な開発workflow基盤です。Claude・Codex・DeepSeekなどのagentをtmuxで動かし、task、test、PR、cross-review、heartbeatを一つのmonitorで確認できます。

旧`10-agent-tools`との移行・rollback経路も持ちますが、通常はこのruntimeだけで任意の開発workspaceを運用できます。

## 1. repositoryの役割

| repository | 役割 |
|---|---|
| `10-agent-tools` | 旧runtime。移行中のrollback用に保持 |
| `11-agent-workflow` | 一般用途の開発workflow runtime。task状態、monitor、cross-review、storage分離 |
| application repository | 製品コード、docs、実装PR、test |

新runtimeへの切り替え後も、旧runtimeのcron、report、state、inbox、worktreeは削除しません。

agent の作業branchは目的・PR系列単位で作成し、同じ目的の後続taskでは既存branch/worktreeを再利用します。目的全体の完了後はPR・未push変更・worktree利用状況を確認してから不要branchを整理します。詳細は[docs/branch-lifecycle.md](docs/branch-lifecycle.md)を参照してください。

## 2. 最短セットアップ

workspaceは任意のディレクトリを使えます。以下は、この環境での構成例です。`~/work/legacy`を固定パスとして要求するものではありません。workspace直下に`agents.yaml`を置き、配下に対象repositoryを配置してください。

```text
<your-workspace>/
├── agents.yaml
├── 01-ghost-front/
├── 11-agent-workflow/
└── ...
```

### agents.yamlの探索順

agent起動時は次の順で設定を探します。

1. `AGENTS_YAML`で明示したファイル
2. workspace直下の`agents.yaml`
3. `11-agent-workflow/agent-notify/agents.yaml`のfallback

projectごとにagent構成を管理する場合は、workspace直下の`agents.yaml`を推奨します。
10-agent-toolsと11-agent-workflowを同時に使う期間は、`session:`を明示してtmux sessionを分けます。

### cross-review設定

以下の`~/work/legacy`はパスの例です。実際のworkspaceに置き換えてください。

```bash
cd ~/work/legacy/11-agent-workflow
cp cross-review/config.local.example.sh cross-review/config.local.sh
```

`REPOS`は次の形式です。

```bash
REPOS=(
  "jibunsee-react|aidabo/jibunsee-react|$HOME/work/legacy/01-ghost-front|$HOME/work/legacy/01-ghost-front-agent-workflow-review"
  "agent-workflow|aidabo/agent-workflow|$HOME/work/legacy/11-agent-workflow|$HOME/work/legacy/11-agent-workflow-agent-workflow-review"
)
```

4列目は、10-agent-toolsと共有しないreview専用worktreeです。

### 設定確認

```bash
bin/agent-workflow check
```

`gh`認証、`python3`、`flock`、`tmux`、`REPOS`を確認します。

tmuxの設定（Oh my tmuxの上に足すキー・スクショ受け渡し）は`bash tmux/install.sh`で入れます。詳しくは[tmux/README.md](tmux/README.md)を見てください。

## 3. 普段使うcommand

利用者向けの起動・終了手順は[docs/operator-guide.md](docs/operator-guide.md)を正本にします。通常利用は次の起動です。

```bash
bin/agent-workflow agent
bin/agent-workflow monitor
# worker session + orchestrator session
bin/agent-workflow agent orch
```

| command | 意味 |
|---|---|
| `agent` | 設定を確認してtmuxのagent paneを起動 |
| `agent orch` | worker paneとorchestrator（controller/provider/monitor）を起動。orchestrator失敗時はworkerだけ継続 |
| `monitor` | agent、task、PR、review状態を表示 |
| `start-orchestrator` | 専用のorchestrator tmux sessionを起動 |
| `checkpoint` | taskの再開情報を保存 |
| `checkpoint prune` | 古い完了taskのcheckpointをdry-run確認・整理 |
| `branch-cleanup` | 完了した目的系列のbranch/worktree cleanup候補をdry-run確認・整理 |
| `resume` | 未完了taskとresume promptを表示 |
| `shutdown --detach` | 現在のtmux clientだけ切断し、agentは動かし続ける |
| `shutdown --terminate` | active taskをcheckpoint保存してworker／orchestrator sessionを終了 |

起動済みworker session内の任意paneから、orchestrator sessionだけを操作できます。

```bash
@orch start   # または @orch up
@orch help
@orch status
@orch tasks
@orch stop    # または @orch down
```

`@orch`の役割と人・orchestrator・workerの境界は[orchestrator role](docs/orchestrator-role.md)、今の流れは[workflow](docs/workflow.md)を参照してください。`status`、`tasks`、`task`、`command`、`summary`はcontroller sessionが停止中でも即時に読み取れます。`cancel`もcontroller停止中に実行でき、queuedまたはlease期限切れでowner processが終了したcommandを取り消します。interview・plan・assignなどの変更commandはcontrollerへqueueされます。

`agent orch`はorchestratorを先にdetach起動し、その後worker sessionを起動します。orchestratorが起動できない場合もworkerは継続します。`start`/`stop`はqueue commandではなくtmux sessionの起動・停止です。

monitorはrequirement/planの状態、未割当taskと待機理由、割当済み・実行中taskを表示する。完了taskは`a`の全task表示で確認できる。

画面だけを離れる場合は`bin/agent-workflow shutdown --detach`、マシン再起動前などagentを終了する場合は`bin/agent-workflow shutdown --terminate`を使います。terminateはcheckpoint保存に失敗した場合sessionを終了せず、成功時は次回用のresume確認・起動commandを表示し、`<state-root>/shutdown/last-resume.sh`にも保存します。monitorは既定では残し、必要な場合だけ`--include-monitor`を付けます。

### workflow.yaml

`workflow.yaml.example`をworkspace直下の`workflow.yaml`へコピーし、session名・state root・自動進行方針を一か所で管理できる。解決結果は次で確認する。

```bash
bin/agent-workflow config --workspace "$PWD"
AGENT_WORKFLOW_CONFIG=/path/to/workflow.yaml bin/agent-workflow config --workspace "$PWD"
```

`continue_after_review`と`review_followup_mode`はagent/cross-reviewのruntime設定である。既定は`true` / `blocking`で、workspaceに設定ファイルがない場合もレビュー完了後にblocking指摘のfollow-up task/worktreeを作り、実装workerをmerge前に解放する。逐次動作を維持する既存workspaceは`workflow.yaml`に`continue_after_review: false`と`review_followup_mode: none`を設定する。merge待ち上限は`max_merge_waiting_prs: 30`（1〜30）で変更できる。継続時も元PRは自動mergeせず、人がmergeする。

application repositoryのpackage.jsonから呼ぶ場合は、次のようにします。

```json
{
  "scripts": {
    "agent": "bash $HOME/work/legacy/11-agent-workflow/bin/agent-workflow agent",
    "monitor": "bash $HOME/work/legacy/11-agent-workflow/bin/agent-workflow monitor"
  }
}
```

## 4. taskの進め方

実装agentのpaneへ要件を自然文で伝えます。

```text
この目的をplanに整理し、独立taskは分割して並列に進めてください。
完了条件、test、PR、review条件もtaskごとに決めてください。
```

現在はagentがplanとtask分割を行い、`agent-status`でdraftを保存します。orchestratorは要件確認前にworkspaceのソース構成・`docs/**`・既存workflow stateを読み取れます。Claude/Codex/DeepSeek wrapper、interactive interview、要件artifact化、fixture planner、plan review gateが利用できます。plan承認後の明示assignとreconcileも利用できます（[workflow](docs/workflow.md)）。

provider adapterはworkspace内の設定で実行します。adapterはstdinのJSONを受け、同じoperationを持つ`schema_version: 1`のJSONをstdoutへ返します。provider固有の認証情報やprompt履歴はworkflow stateへ保存しません。configのcommandはworkspaceの信頼境界内で、現在の環境変数を引き継いで実行するため、信頼できるworkspaceの設定だけを使用します。

task状態の例：

割当済み task の `ASSIGNMENT_ID` は通知または `resume` 出力の値を使います。

```bash
bin/agent-workflow status begin \
  --workspace "$PWD" --agent codex --task-id task-001 --assignment-id "$ASSIGNMENT_ID" \
  --repo aidabo/jibunsee-react --repo-dir "$PWD" --phase coding \
  --goal "機能を実装する"

bin/agent-workflow status heartbeat \
  --workspace "$PWD" --agent codex --task-id task-001 --assignment-id "$ASSIGNMENT_ID"
```

taskの流れは次のとおりです。

```text
planned → ready → in_progress → ready_for_review → done
                                      ↓
                                needs_human
```

## 5. PRとcross-review

通常の流れは次のとおりです。

```text
要件 → plan/docs PR・task草案 → 人がmerge（承認。botがplan approve）→ 割り当て → coding → test → PR → cross-review → 人がmerge
```

Phase 1/2のplan・task操作例（`plan-approve`はふだんbotが行います。下は手動の予備です）：

```bash
bin/agent-workflow status plan-create --workspace "$PWD" --plan-id plan-001 \
  --title "短い計画名" --requirement "達成したいこと"
bin/agent-workflow status requirement-create --workspace "$PWD" --requirement-id req-001 \
  --background "背景" --problem "困りごと" --desired-outcome "期待結果" \
  --acceptance-criteria "確認できる完了条件"
bin/agent-workflow status plan-create --workspace "$PWD" --plan-id plan-002 \
  --title "artifactからの計画" --requirement-id req-001
# open_questionsが残るrequirementはneeds_clarificationのためplan-createできない
bin/agent-workflow status task-create --workspace "$PWD" --task-id task-001 \
  --plan-id plan-001 --summary "作業概要" --goal "完了条件"
bin/agent-workflow status plan-approve --workspace "$PWD" --plan-id plan-001
bin/agent-workflow status assign --workspace "$PWD" --task-id task-001 --agent codex
bin/agent-workflow status revision-review --workspace "$PWD" --task-id task-001-r1 \
  --review-status approved
bin/agent-workflow status reconcile --workspace "$PWD"
# 承認済みplanの依存関係なしtaskを空きworkerへ並列assign
bin/agent-workflow status assign-ready --workspace "$PWD" --plan-id plan-001 \
  --agent codex --agent claude --agent deepseek
# worker paneは割当eventをpollして内容を受け取る（--ackで既読化）
bin/agent-workflow status worker-poll --workspace "$PWD" --agent codex --ack
```

新規割り当ての通知にある `assignment_id` は、その割り当ての状態更新用 ID です。worker は同じ task の `begin` / `update` / `heartbeat` / `test` / `end` / `checkpoint` に毎回 `--assignment-id <通知の値>` を付けます。再割り当て前の ID、他 agent の更新、ID の省略は拒否されます。稼働中の旧形式 task は担当 agent が ID を省略して更新できます。担当外 agent の更新は新旧とも拒否されます。ID は認証 secret ではありません。

`bin/agent-workflow agent` 起動時は、`agents.yaml`のCLI worker一覧をmonitorへ渡します。monitorは一意にidleなworker paneを確認してから、承認済みplanのready taskを割り当てます。MERGED検出後も依存関係を満たす次taskへ自動継続します。planの承認は人が計画のdocs PRをmergeすることで、botが次の見回りでplan approveします。task作成、monitor起動は別の操作です。

merge後に次taskが割り当てられると、monitorは`agents.yaml`から設定されたagentのassignment eventを、同じworkspace/repositoryにある一意なidle paneへ自動配送する。busy・別workspace・複数pane・pane不在では配送せず、eventをqueueへ保持する。

実装agentはtask開始時に`repo`と`branch`をstatusへ記録します。PR番号は必須ではなく、monitorの`advance`が同じbranchのPRを自動でtaskへ紐付けます。

```bash
bin/agent-workflow status begin --workspace "$PWD" --agent codex --task-id task-001 \
  --assignment-id "$ASSIGNMENT_ID" --repo aidabo/example --branch feat/task-001 --phase coding --goal "実装する"
bin/agent-workflow status update --workspace "$PWD" --agent codex --task-id task-001 \
  --assignment-id "$ASSIGNMENT_ID" --phase code_human_review --state waiting_user --task-status ready_for_review
```

状態を変更せずpaneだけ起動・再接続したい場合は`--no-assign`を、checkpoint promptの自動投入も止める場合は`--no-resume`を指定します。

AI orchestratorのfixture運用例：

```bash
# 要件確認の前に、対象workspaceのsource/docs/stateを確認する（読み取り専用）
bin/agent-workflow status workspace-inspect --workspace "$PWD" --docs-dir docs
# provider wrapperへpreflight付きの要件入力を渡す（入力/configはworkspace相対）
bin/agent-workflow orchestrator run interview --workspace "$PWD" \
  --provider claude --config providers.json --input answers.json \
  --output clarified.json
# 対話式に一問ずつ確認する場合（会話全文は保存しない）
bin/agent-workflow orchestrator run interview --workspace "$PWD" \
  --provider claude --config providers.json --interactive \
  --output clarified.json
# critic/verifierだけ、複数providerをread-onlyで並列実行してfindingsを集約する
bin/agent-workflow orchestrator fanout critic --workspace "$PWD" \
  --provider claude --provider codex --provider deepseek \
  --config providers.json --input plan.json
# fanout findingsをplan-reviewへ取り込む（自動approveはしない）
bin/agent-workflow status plan-review-import --workspace "$PWD" \
  --plan-id plan-001 --input orchestrator-findings/critic-findings.json
# orchestrator sessionから回答fixtureをartifactへ変換する場合
# answers.jsonはbackground/problem/desired_outcome、acceptance_criteria、risk_level等を含む
bin/agent-workflow status requirement-interview --workspace "$PWD" \
  --requirement-id req-001 --input clarified.json --interview-mode targeted --round 1
bin/agent-workflow status planner-fixture --workspace "$PWD" \
  --requirement-id req-001 --plan-id plan-001 --input planner.json
bin/agent-workflow status plan-review --workspace "$PWD" --plan-id plan-001 \
  --review-status changes_requested --critic-finding "scopeを分割する"
# findingsを解消した後、明示的にクリアして承認へ進める
bin/agent-workflow status plan-review --workspace "$PWD" --plan-id plan-001 \
  --review-status approved --clear-findings
bin/agent-workflow status plan-approve --workspace "$PWD" --plan-id plan-001
```

このfixtureはprovider非依存のdraft生成で、LLM呼び出し・自動assign・pane入力は行いません。`planner.json`はworkspace相対で、空でない`tasks`配列（`task_id`/`summary`/`goal`）が必要です。

pipeline管理taskの`assign`は承認済みplanの未着手taskだけを割り当てます。legacy taskは既存互換のため
plan承認なしでもassignできます。作業開始前の取り消しは`unassign --task-id task-001`、手動でのdone/stale task再割り当ては拒否されます。
ただしmonitorはheartbeatが止まったbusy/in_progressのplan-workだけを、同じtask identityで自動回復します。

手動で1件のレビューを開始する場合：

```bash
bin/agent-workflow review jibunsee-react 123
```

NEEDS YOUやレビュー上限後に、人が続行を決めた場合：

```bash
bin/agent-workflow review jibunsee-react 123 --force
```

agent paneへは次のように自然文で指示できます。

```text
NEEDS YOUなので、PR #123を再確認してください。指摘があれば修正し、test後にpushして再レビューしてください。
```

`--force`はレビュー上限を解除するだけで、自動mergeは実行しません。mergeは人が判断します。

## 6. cron

cronは必要な場合だけ設定します。

| 種類 | 役割 |
|---|---|
| cross-review watch | 未レビューPRを定期的に探してreviewerを起動 |
| merge observer | `automation:auto-merge`付きPRをdry-run観測 |

まとめて確認・登録・解除できます。

```bash
bin/agent-workflow cron check
bin/agent-workflow cron install
bin/agent-workflow cron uninstall
```

`agent` を起動すると、cron（cross-review の巡回 2 分ごと・merge observer 5 分ごと）が無いか、別の clone の古いパスを指していれば自動で入れ直します（元の crontab は `~/.cache/agent-workflow/` に保存。止めるのは `cron uninstall`。`cron install` するまで自動では入れ直さない。一時的に止めるなら `AGENT_WORKFLOW_NO_CRON=1`）。`cron install` は marker 付きの自分の行だけを管理し、ほかの cron 行は変えません。`cron check` は古いパスを「stale」と表示し、observer が無いか stale なら exit 1 です。

## 7. 保存場所と旧runtimeからの切り替え

| データ | 10-agent-tools | 11-agent-workflow |
|---|---|---|
| review report | `.agent-tools/reviews/` | `.agent-workflow/reviews/` |
| review state | `~/.cache/cross-review/state/` | `~/.cache/agent-workflow/cross-review/state/` |
| inbox | `10-agent-tools/cross-review/inbox/` | `11-agent-workflow/cross-review/inbox/` |
| review worktree | `<project>-review` | `<project>-agent-workflow-review` |
| agent session | 旧設定 | `<workspace>-agent-workflow-agents` |
| orchestrator session | 旧設定 | `<workspace>-agent-workflow-orchestrator` |
| monitor session | `agents-monitor` | `agent-workflow-monitor` |

切り替えは、canary repositoryで新領域を確認してから全repositoryへ広げます。両runtimeで同じPRを同時にreviewしないでください。

問題があれば、11側のcronを解除して10側へ戻せます。旧report、state、inbox、worktreeは削除しません。

詳細：[docs/storage-separation.md](docs/storage-separation.md)

## 8. 詳細資料

- [docs/commands.md](docs/commands.md)：よく使うコマンド（こんなときはこれ）
- [docs/operator-guide.md](docs/operator-guide.md)：利用者向けの起動・操作・終了・再開手順
- [docs/usage.md](docs/usage.md)：command・設定・cronの詳細
- [docs/workflow.md](docs/workflow.md)：task state machine
- [docs/interview-plan-task-video.md](docs/interview-plan-task-video.md)：interviewから仕様・plan・task・動画までの全体図とsequence
- [docs/architecture.md](docs/architecture.md)：構成とrepository境界
- [docs/context-and-references.md](docs/context-and-references.md)：screenshot/reference設定
- [docs/monitor.md](docs/monitor.md)：monitor設計
- [docs/auto-merge-gate.md](docs/auto-merge-gate.md)：auto-merge dry-run
- [docs/storage-separation.md](docs/storage-separation.md)：旧runtimeとの分離・rollback
- [docs/phase5-resume.md](docs/phase5-resume.md)：再起動後のcheckpoint/resume設計
- [tmux/README.md](tmux/README.md)：tmux設定（スクショ受け渡し・ペインの帯・`Prefix + L`）、環境変数、音声入力（Win+H）の準備
