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

## providers.conf（AI CLI の一覧）

- 場所はリポジトリの `agent-notify/providers.conf`。git で管理し、workspace ごとには持たない。
- 1 行 1 provider、4 列（空白区切り）: 名前（agents.yaml の `cli:`）・PATH で探すコマンド・launcher を指す環境変数（無ければ `-`）・skill フォルダ（HOME から。無ければ `-`）。

  ```text
  claude    claude    -                  .claude/skills
  codex     codex     -                  .codex/skills
  deepseek  deepseek  DEEPSEEK_LAUNCHER  -
  gemini    gemini    -                  .gemini/skills
  ```

- 空行と `#` で始まる行は読まない。列の数が違うと `ファイル:行番号: need 4 columns ...` で止まる。
- ファイルを直接読むのは `src/agent_workflow/providers.py` だけ。`bin/agent-workflow providers` は名前を 1 行ずつ出し、一部のシェルは `agent-notify/providers.sh` を通して一覧を読む（CLI ごとの起動や通知など、まだ名前を直接書いている所もある）。テストでは `AGENT_WORKFLOW_PROVIDERS_CONF` で別のファイルを指せる。
- 既定のレビュアー（`reviewers_for`）は、作者を除いた人を conf の順に（deepseek の PR だけ codex が先）、先の 2 人まで（下の上限）。gemini は `gemini` コマンドが PATH にある機械でだけ候補になる（4 番目なので、上限 2 のままでは選ばれない）。
- 1 つの PR のレビュー担当は、多くても 2 人（上の順で先の 2 人）。CLI が増えてもレビューが増えすぎないように。変えるときは `cross-review/config.local.sh` に `export AGENT_WORKFLOW_MAX_REVIEWERS=3`（1 以上。ほかの値は 2）。
- 一時的にレビュー担当から外すには、`cross-review/config.local.sh` に `export AGENT_WORKFLOW_SKIP_REVIEWERS="gemini"`（スペース区切り）。cross-review・monitor・observe はどれもこのファイルを読むので、全部で外れる。pane や作者の見分けは変わらない。戻すときはこの行を消す。
- どの pane でどの CLI を動かすかは今までどおり `agents.yaml` の `cli:` で決める。
- 新しい CLI は一覧に 1 行足すだけでは使えない。手順は [adding-a-provider.md](adding-a-provider.md)。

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
| `observe` | `automation:auto-merge`ラベル付きopen PRを一括観測する。`config.local.sh` に `AGENT_WORKFLOW_SELF_UPDATE=1` があるときだけ、最後にこの checkout を origin/main に早送りする（`scripts/self-update.sh`。main で手の変更が無いときだけ、ほかは 1 行知らせて何もしない。既定は手動） | cron、夜間のdry-run観測 |
| `cron check` | cross-reviewとobserverのcron登録状態を確認する | 初回設定の確認 |
| `cron install` | cross-review watchとobserverをcrontabへ登録する（`agent` の起動時にも、無い・古いパスなら自動で入れ直す。止めるのは `AGENT_WORKFLOW_NO_CRON=1`） | 自動レビュー・夜間観測を有効化 |
| `cron uninstall` | 上記cron登録を解除する | 自動実行を止める（`agent` 起動時の自動登録も、`cron install` するまで止まる） |
| `pane-restore [役目か pane 名]` | 閉じた worker pane を印と CLI 付きで作り直す（`@orch pane-restore` も同じ） | pane を間違えて閉じたとき |
| `tag-pane <役目>` | 手で作った pane に役目の印（claude・codex・deepseek・gemini）を付ける | 手で pane を作ったとき（CLI 起動の前） |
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

このコマンドはcross-reviewのwatchを2分ごと（`CR_WATCH_CRON_MINUTES`で1〜59分）に登録し、既存crontabのバックアップを`$HOME/.cache/agent-workflow/cross-review/`へ保存する。解除は次で行う。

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
orchestrator_provider: codex   # all（既定。agents.yaml の CLI agent 全員）| claude | codex | deepseek | gemini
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

## 手で操作する（予備・試験用）

ふだんは bot と `@orch` が行う。README から移した例。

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
