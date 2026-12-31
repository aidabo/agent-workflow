# プロジェクトからの利用方法

`11-agent-workflow`を各アプリケーションrepositoryから呼び出す入口は、
`bin/agent-workflow`である。実体を各開発repositoryへcopyせず、workflow repositoryの絶対パスから呼び出す。

起動・終了・再起動の利用者向け手順は[operator guide](operator-guide.md)を正本にする。このページは全commandの一覧と詳細操作を扱う。

## 初回設定

```bash
WORKFLOW_HOME=/path/to/11-agent-workflow
WORKFLOW="$WORKFLOW_HOME/bin/agent-workflow"
```

```bash
cd "$WORKFLOW_HOME"
cp cross-review/config.local.example.sh cross-review/config.local.sh
```

`cross-review/config.local.sh`の`REPOS`に監視するrepositoryを追加する。

```bash
REPOS=(
  "jibunsee-react|aidabo/jibunsee-react|$HOME/work/legacy/01-ghost-front|$HOME/work/legacy/01-ghost-front-agent-workflow-review"
  "agent-workflow|aidabo/agent-workflow|$HOME/work/legacy/11-agent-workflow|$HOME/work/legacy/11-agent-workflow-agent-workflow-review"
)
```

各要素は、表示名、GitHub repository、作者の作業tree、review用worktreeの順番である。

```bash
"$WORKFLOW" check
```

`gh auth status`、`python3`、`flock`、`tmux`、`REPOS`が確認される。

## プロジェクトからの起動

アプリrepositoryのルートから呼び出す。

割当済み task の `ASSIGNMENT_ID` は worker-poll の通知 JSON または `resume` の `resume_candidates[].assignment_id` から取得します。割り当てを経ずに開始する task では `--assignment-id` を省きます。

```bash
"$WORKFLOW" agent
"$WORKFLOW" monitor
"$WORKFLOW" status begin \
  --workspace "$PWD" --agent codex --task-id task-001 --assignment-id "$ASSIGNMENT_ID" \
  --repo aidabo/jibunsee-react --repo-dir "$PWD" --phase coding \
  --goal "実装する"
"$WORKFLOW" review jibunsee-react 123
```

利用者が通常使う入口は`agent orch`と`monitor`である。`agent`はworkerだけを起動し、`agent orch`はworkerとorchestratorをまとめて起動する。`status`、`review`、`gate`、`observe`は個別操作やcron用の上級者向け入口として残している。

## state root の選び方

`--state-root` を渡せばそれを使う。無ければ環境変数 `AGENT_WORKFLOW_STATE_ROOT`、それも無ければ `<workspace>/.agent-workflow/state`。
環境変数の state root は `AGENT_WORKFLOW_WORKSPACE` の workspace のもの。`--workspace` がその workspace でも中のフォルダでもないときは、別の project の state に書かないよう exit 2 で止まる（2026-12-30〜）。別の project を触るときは `--state-root` を渡すか、2 つの環境変数を外す。

## command一覧

| command | 用途 | 使う場面 |
|---|---|---|
| `check` | `gh`、`python3`、`flock`、`REPOS`設定を検査する | 初回設定、cron切り分け |
| `agent` | `check`後にtmuxのagent paneを起動する | 毎日の作業開始 |
| `agent orch` | workerとorchestratorの両方を起動する（orchestrator失敗時はworkerのみ継続） | 複数agentの作業開始 |
| `monitor` | agent/task/cross-reviewの監視画面を開く | 作業状況の確認 |
| `orchestrator start` | controller・複数provider pane・monitorを同じtmux sessionへ起動する | 複数agentからorchestratorを使うとき |
| `orchestrator command` | agent paneからcanonical commandをqueueへ送る | `status`／`tasks`／`task`の確認 |
| `orchestrator controller` | queueを処理してresultをstateへ保存する | orchestrator sessionのcontroller |
| `status` | taskのbegin、heartbeat、test、context、endを操作する | agentがtask状態を更新するとき |
| `status pipeline-events` | interview/plan/review/assign/mergeの直近stateイベントを表示する | 上流pipelineの停止点・遷移を確認するとき |
| `checkpoint` | taskの再開情報（review結果を含む）を保存する | 作業中の重要イベント、停止前 |
| `checkpoint prune` | 古い完了taskのcheckpoint候補を表示・削除する | サイズ整理（既定dry-run） |
| `resume` | 未完了taskとresume promptをJSONで表示する | tmux/マシン再起動後 |
| `shutdown --detach` | 現在のtmux clientだけ切断する | 作業を裏で継続するとき |
| `shutdown --terminate` | checkpoint後にworker／orchestrator sessionを終了する | マシン再起動前 |
| `review` | standalone cross-review wrapperを呼び出す | 1件のPRを手動でレビューするとき |
| `gate` | 1件のPRをdry-run判定する | 1件の`ELIGIBLE`/`BLOCKED`確認 |
| `observe` | `automation:auto-merge`ラベル付きopen PRを一括観測する | cron、夜間のdry-run観測 |
| `cron check` | cross-reviewとobserverのcron登録状態を確認する | 初回設定の確認 |
| `cron install` | cross-review watchとobserverをcrontabへ登録する（`agent` の起動時にも、無い・古いパスなら自動で入れ直す。止めるのは `AGENT_WORKFLOW_NO_CRON=1`） | 自動レビュー・夜間観測を有効化 |
| `cron uninstall` | 上記cron登録を解除する | 自動実行を止める（`agent` 起動時の自動登録も、`cron install` するまで止まる） |
| `pane-restore [役目か pane 名]` | 閉じた worker pane を印と CLI 付きで作り直す（`@orch pane-restore` も同じ） | pane を間違えて閉じたとき |
| `tag-pane <役目>` | 手で作った pane に役目の印（claude・codex・deepseek）を付ける | 手で pane を作ったとき（CLI 起動の前） |
| `status plan-hold --plan-id <id> --reason <理由>` | 計画を保留にして割り当てを止める（`--resume` で戻す） | 間違えて承認（マージ）した計画を止めるとき |
| `status plan-findings-ack --plan-id <id>` | 「指摘ありでマージ」の知らせを確認済みにする | マージ時の指摘を見終わったとき |
| `status task-decide --task-id <id> --answer <判断>` | 判断待ちの task に人の判断を記録して再開する（monitor の `o` と同じ） | agent が判断待ちで止めたとき |

`status pipeline-events`は`<state-root>/pipeline/events.jsonl`から直近の状態遷移だけを返す。directory/fileは0700/0600で作成し、会話本文やprovider promptは記録しない。unsafe IDまたは秘密値を含むイベントは安全のため記録を省略する。例: `{"stage":"interview","action":"summary_confirmed","status":"succeeded","task_id":"task-001"}`。`--limit`は1〜500件を指定する。

worker session内の任意paneでは、`@orch start`（`@orch up`）でorchestrator sessionを起動し、`@orch stop`（`@orch down`）で停止できます。これらはtmuxのsession操作です。`@orch status`はqueueの滞留状況も表示します。`@orch command COMMAND_ID`でcommandの状態と結果を確認し、`@orch cancel COMMAND_ID`でqueued中、またはlease期限切れでowner processが終了したprocessing commandを取り消せます。controllerを通るworkflow操作は、利用者向けには`@orch status`、`@orch tasks`、`@orch task`、`@orch interview`、`@orch adopt`、`@orch assign`、`@orch explain-video`を使います。interviewの質問・回答・closeはagentが内部処理し、利用者はrun IDを入力しません。

`@orch status` と `@orch tasks` はworkspaceの `agent-context.json` に登録された各repositoryの `docs/` も読み取り、Markdownからplan/task参照を `project_artifacts` / `project_tasks` として返します。各記録にはsource pathと最終更新時刻が付きます。同じrepository内の複数文書にあるtask IDは1件にまとめ、workflow state JSONへは取り込みません。未mergeのPR branchは登録repositoryのcheckoutへ反映されるまで表示されません。割当やstate更新は引き続きworkflow state上のtaskだけが対象です。`tasks --state`はworkflow JSONのtaskだけを絞り、読み取り専用の`project_tasks`は絞りません。登録パスの読み取り警告は`project_artifacts_warnings`で確認できます。

承認済みsource planのtaskをworkflowへ反映する場合は、`@orch adopt --project PROJECT --task-id TASK_ID`を明示実行します。新規採用はsource planが`docs/plan.md`でapprovedと確認できる場合だけ行います。採用したworkflow taskにはsource path・更新時刻・実行者を記録し、同じproject・plan・taskの再実行は既存taskを変更せず、source metadataが変わった場合は`source_changed`と旧task/current sourceの両方を返します。source文書は変更しません。MarkdownのH1をsummaryに使い、acceptance criteriaは自動補完しないため、割当て前にsource文書で受入条件を確認します。採用taskは未割当のまま登録し、実装開始には別途`@orch assign TASK_ID AGENT`が必要です。採用後は`@orch tasks`にMarkdown側の同じtaskを重複して出さず、workflow taskのsource provenanceから確認できます。

Markdownはファイル先頭40行以内に次のmetadataを置きます。planは`docs/plan.md`だけを対象にし、task宣言は同じrepository内でtask IDごとに重複排除します。

```md
- plan: plan-example (approved)
- task: task-example (G0)
- status: ready for implementation
```

`agent orch`と`monitor`は利用者向けの主要commandである。通常のinterview後フローで利用者がすることは、`@orch interview`（monitor の `o` キーで回答）と、計画の docs PR の merge（それが承認で、bot が plan approve する。`@orch plan approve` は手動の予備）である。実装taskのassignは、明示した`AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS`、または`AGENTS_YAML`／workspaceの`agents.yaml`／同梱`agent-notify/agents.yaml`から解決したproviderを使ってcontrollerが行う。controllerの優先順は`auto-assign.disabled`（停止）→明示env→`AGENTS_YAML`→workspace→同梱設定である。`AGENTS_YAML`を明示した場合にファイルが無い・読めないときはfallbackせず自動assignを停止する。providerを1つも解決できない場合や例外時だけ`@orch assign`を人が使う。`check`は破壊的操作をせず、設定不備ならexit `78`で終了する。`gate`はexit `0`がELIGIBLE、`exit 2`が通常のBLOCKED、`exit 78`が設定不備、その他がgate errorである。`observe`は通常のBLOCKEDでは成功終了し、GitHub一覧取得やgate自体のエラーがある場合だけ非0で終了する。`gate`と`observe`はtmuxを必要としないため、cron環境でも実行できる。

`shutdown --detach`はagentを停止せず、現在のtmux clientだけを切断します。`shutdown --terminate`はactive taskをcheckpoint保存してからworker／orchestrator sessionを終了し、次回のresume確認・起動commandを表示して`<state-root>/shutdown/last-resume.sh`へ保存します。orchestrator内のmonitor paneは同時に終了し、別途起動した`agent-workflow-monitor` sessionは既定では残ります。checkpoint保存に失敗した場合はsessionを終了しません。別monitor sessionも終了する場合だけ`--include-monitor`を指定します。

詳細commandの例：

`ASSIGNMENT_ID` は割り当て通知または `resume` 出力から取得します。割り当てを経ずに開始した旧形式 task では `--assignment-id` を省きます。

```bash
"$WORKFLOW" check
"$WORKFLOW" status heartbeat --workspace "$PWD" --agent codex --task-id task-001 \
  --assignment-id "$ASSIGNMENT_ID" # 新規割当の通知または resume 出力から取得
"$WORKFLOW" review agent-workflow 123
"$WORKFLOW" gate --repo=jibunsee-react --pr=123
"$WORKFLOW" observe
"$WORKFLOW" cron check
"$WORKFLOW" cron install
```

## auto-merge dry-run

対象PRに明示的にラベルを付ける。

```bash
gh pr edit 123 -R aidabo/jibunsee-react --add-label automation:auto-merge
```

1件だけ確認する場合：

```bash
"$WORKFLOW" gate --repo=jibunsee-react --pr=123
```

全repositoryの対象PRを観測する場合：

```bash
"$WORKFLOW" observe
tail -n 20 "$HOME/.cache/agent-workflow/auto-merge-observe.jsonl"
```

`observe`と`gate`は判定・記録だけを行い、`gh pr merge`は呼ばない。

## 任意のログ・lock設定

既定値を使う場合は設定不要である。保存先を変える場合だけ指定する。

```bash
export AUTO_MERGE_OBSERVE_LOG="$HOME/.cache/agent-workflow/observe.jsonl"
export AUTO_MERGE_OBSERVE_LOCK="$HOME/.cache/agent-workflow/observe.lock"
```

## cronの役割と初回設定

cronは2種類ある。

| 種類 | command | 目的 | 必須条件 |
|---|---|---|---|
| cross-review watch | `cross-review/watch.sh` | 未レビューPRを探し、reviewerを起動する | 深夜もPRレビューを自動継続する場合は必要 |
| merge observer | `agent-workflow observe` | opt-in PRのdry-run判定を記録する | 夜間の判定ログを取る場合だけ必要 |

`agent` を起動すると両方の cron が自動で入る（無いときや別の clone を指すときだけ。分の設定は変えない）。要らなければ `cron uninstall`（以後 `agent` 起動でも入れ直さない）。

まず設定を確認する。

```bash
"$WORKFLOW_HOME/cross-review/install.sh" --check
```

cross-reviewの自動レビューを有効にする場合は、configを編集してから次を一度実行する。

```bash
"$WORKFLOW_HOME/cross-review/install.sh"
```

このコマンドはcross-reviewのwatchを2分ごと（`CR_WATCH_CRON_MINUTES`で1〜59分）に登録し、既存crontabのバックアップを`$HOME/.cache/agent-workflow/cross-review/`へ保存する。10-agent-toolsのcron行は変更しない。解除は次で行う。

```bash
"$WORKFLOW_HOME/cross-review/install.sh" --uninstall
```

cross-review watchとmerge observerをまとめて管理する場合は、次のcommandを使う。

```bash
"$WORKFLOW" cron check
"$WORKFLOW" cron install
"$WORKFLOW" cron uninstall
```

`cron install`を使わず、merge observerだけを手動登録したい場合は次の行を使う。通常は`cron install`がwatchとobserverの両方を登録するため、この行を追加しない。

```cron
*/5 * * * * /path/to/11-agent-workflow/bin/agent-workflow observe >> $HOME/.cache/agent-workflow/observe.cron.log 2>&1
```

cron環境では`gh`、`python3`、`flock`、reviewer commandがPATHにあることを確認する。observerは重複起動をlockで防ぎ、一覧取得・gate異常時は非0終了する。どちらのcronもmerge操作は実行しない。

## @orch の agent を project ごとに決める（2026-12-30〜）

1 つの workspace が 1 つの project。state・controller・orch session は workspace ごとに分かれているので、
project1 は claude、project2 は codex、のように別々の agent が @orch の bot になれる。

```yaml
# <workspace>/workflow.yaml
orchestrator_provider: codex   # all（既定。agents.yaml の CLI agent 全員）| claude | codex | deepseek
```

- `agent-workflow agent orch`（`agent-orchestrator-session`）は、この agent の bot の pane だけを開く。`--provider` で一時的に変えられる。
- 違う agent で起動中の session には attach しない（`--force` で新しい session）。
- その bot が出す PR は、今までどおり `provider:<agent>` label で区別できる。新しい label は足さない（GitHub の呼び出しを増やさないため）。

## bot の通し試験（偽の agent）

```bash
scripts/e2e-fake.sh          # 2〜3 分。OK なら exit 0
KEEP=1 scripts/e2e-fake.sh   # 一時フォルダを残して中を見る
```

本物の tmux・controller・monitor を、一時フォルダの workspace で動かす。作業する agent は偽物（`scripts/e2e/fake_worker.py`。送られた文から task_id を読み、begin・end を書くだけ）で、AI は使わない。monitor の cross-review は空の設定と一時フォルダで動かすので、PR 一覧を GitHub から読まず、共有キャッシュにも書かない（gh の残り回数の表示だけは `gh api rate_limit` を呼ぶ。これは回数に数えられない）。
計画の作成と承認（人の操作）のあと、3 task（c は a の後）が人の操作なしで割り当て・送信・完了するかを見る。終わると自分の tmux session と一時フォルダを消す。

## GitHub API の使用量を測る

```bash
mkdir -p ~/.cache/agent-workflow
nohup scripts/gh-usage-sample.sh 2>> ~/.cache/agent-workflow/gh-usage.log &   # 5 分ごと 24 時間、gh-usage.csv に記録。端末を閉じても続く
scripts/gh-usage-sample.sh --summary   # 1 時間あたり: core は REST の回数、graphql は GitHub のポイント。期間・記録数・抜けも出る
```

`gh api rate_limit` は使用量に数えられない。数は同じ GitHub アカウントのほかの使い方（手で打つ gh など）も含む。
