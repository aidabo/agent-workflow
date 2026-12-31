# 利用者向け運用ガイド

このページは、任意の開発workspaceでagent-workflowを「起動する・確認する・止める・再開する」ための入口です。特定のrepository配置や`~/work/legacy`を前提にしません。

よく使うコマンドを場面から引くときは[よく使うコマンド](commands.md)（`agent-workflow help` にも要約）。
内部設計やtask JSONの仕様は[workflow](workflow.md)、orchestrator commandの詳細は[orchestrator command ingress](orchestrator-command-ingress.md)、checkpointの詳細は[phase 5](phase5-resume.md)を参照してください。

## まず覚えること

| 名前 | 役割 |
|---|---|
| worker session | Claude／DeepSeek／Codexが実作業をするpane。通常は`agent`で起動 |
| orchestrator session | controller、provider pane、monitor paneをまとめたsession。`agent orch`または`@orch up`で起動 |
| separate monitor session | `bin/agent-workflow monitor`で作る別session。通常は`agent-workflow-monitor` |

workerとorchestratorは別sessionです。`@orch`はworker sessionのshell paneや、入力待ちのagentの入力欄でそのまま打てます。orchestrator sessionへ切り替える必要はありません。`@orch status`や`@orch assign`はqueueへ送られ、worker paneへ直接キー入力はしません。

## 初回設定

```bash
cd /path/to/11-agent-workflow
cp cross-review/config.local.example.sh cross-review/config.local.sh
# config.local.shのREPOSを自分のworkspaceに合わせる
bin/agent-workflow check
```

DeepSeekを使う場合は、漏えいしていない新しいキーをshell環境へ設定します。キーをdocsやlauncherへ書きません。

```bash
export DEEPSEEK_API_KEY='新しいDeepSeek APIキー'
```

通常は`~/.bashrc`へ設定し、tmux起動前に`source ~/.bashrc`を実行します。

## 起動手順

### workerとorchestratorを一緒に起動する（推奨）

```bash
source ~/.bashrc
cd /path/to/11-agent-workflow
bin/agent-workflow agent orch
```

これはorchestratorをdetachで起動してからworker sessionへ移ります。orchestratorが起動できなくてもworkerは継続します。その場合はworker paneから`@orch up`で再試行できます。

### workerだけ起動する

```bash
bin/agent-workflow agent
```

worker pane内でorchestratorが必要になったら、任意のClaude／DeepSeek／Codex paneで次を実行します。

```bash
@orch up       # @orch start でも同じ
@orch help
@orch status
@orch tasks
@orch interview
```

### monitorだけ起動する

```bash
bin/agent-workflow monitor
```

通常の入口は`agent orch`とmonitorです。既存sessionへ再接続する場合は、同じworkspaceと`agents.yaml`を使ってください。

## 日常の操作

worker sessionのshell paneかagentの入力欄から、orchestratorへ問い合わせます。

```bash
@orch help
@orch status
@orch tasks
@orch task task-001
```

確定した仕様・plan・taskを利用者向けのMarkdownにまとめる場合は、次を実行します。

```bash
bin/agent-workflow status summary \
  --workspace /path/to/workspace \
  --plan-id plan-001 \
  --output docs/workflow-summary.md
```

このsummaryには、requirementの背景・問題・期待結果・対象・制約・完了条件、planの状態、taskごとの担当・目的・次の操作・受入条件が含まれます。
既存の出力を更新する場合だけ`--force`を付けます。

workflowを変更する操作は明示的に実行します。

```bash
@orch interview
@orch assign task-001 codex
@orch explain-video --plan-id plan-001 --lang ja --voice voicevox:84 --bgm assets/bgm.mp3
```

`@orch interview`を入力するとinteractive modeに入り、agentが自然文で1問ずつ質問する。利用者は自然文で回答し、run IDやquestion IDを入力しない。agentが構造化summaryを作成してcloseすると、summary全体がpaneに表示され、利用者の確認を待つ。確認後にclarified requirementがplanへ進められる。planの承認は、人が計画のdocs PRをマージすること（botが次の見回りでplan approveして割り当てる。`@orch plan approve`は手動の予備）。plan承認後は`@orch explain-video`で仕様・plan・taskを説明する動画requestを作成できる。
詳細なhandoff図は[interview→plan→task→video](interview-plan-task-video.md)を参照する。

`@orch start`／`up`／`stop`／`down`はsession操作であり、queue commandではありません。

## monitorの見方

### 次のステップを確認する

monitorの目的は状態の一覧だけではなく、利用者が次に取る操作を迷わないようにすることである。
各workflowの停止箇所には、`次=`、停止理由、対象のplan/task、入力先を表示する。

利用者が入力する操作は、monitorの表示をコピーしてprovider paneまたは利用者のworkflow入口へ
入力する。agentへ作業を渡す段階では、controllerがassignment notificationを正しいidle agent
paneへ送信し、agent paneに次の内容を表示する。

- taskの目的とsummary
- acceptance criteria
- `next_action`
- 対象repository、worktree、branch
- 作業開始後に更新すべきstatus

したがって、`task=ready`、`plan=draft`、`waiting_user`だけを表示して終了してはいけない。
「人がplanを承認する」「agentをassignする」「agent paneに送信済み」「workerの完了を待つ」など、
次に誰がどこで何をするかを表示する。入力が不要な待機状態では、待機理由と再開条件を表示する。

- `o`: 判断待ち・interviewの質問・確認に答える。人の答えを3日（`human_wait_shelve_days`）待ったものは棚上げされ、「待ち」に`棚上げ中（o キーで再開）`と出る。`o`で答えれば再開する
- `a`: 未割当・待機taskを含める／含めないを切り替え（完了taskは常に表示）
- `j/k` または ↑/↓: task一覧を上下にスクロール
- `g/G`: task一覧の先頭／末尾
- `r`: 更新
- `q`: monitor終了
- `prefix + L`: 前のtmux sessionへ戻る。標準設定は`Ctrl-b`を押してから`Shift-l`

## 画面を離れる／終了する

### agentを動かしたまま画面だけ離れる

```bash
bin/agent-workflow shutdown --detach
```

これは現在のtmux clientだけをdetachします。agent、worker session、orchestrator sessionは動き続けます。

### マシン再起動などでagentを終了する

```bash
bin/agent-workflow shutdown --terminate
```

この順番で処理します。

1. active taskをcheckpointへ保存
2. checkpoint失敗時はsessionを終了せず停止
3. 次回用のresume commandを`<state-root>/shutdown/last-resume.sh`へ保存
4. worker／orchestrator sessionを終了

`agent orch`で起動したorchestrator内のmonitor paneはorchestrator sessionと一緒に終了します。別途`bin/agent-workflow monitor`で起動したseparate monitor sessionは既定では残ります。separate monitor sessionも終了する場合だけ次を使います。

```bash
bin/agent-workflow shutdown --terminate --include-monitor
```

## マシン再起動後の再開

まずcheckpointの候補を確認します。

```bash
cd /path/to/11-agent-workflow
bin/agent-workflow resume --workspace /path/to/workspace
```

terminate時に表示された、または保存されたcommandを使います。

```bash
bash /path/to/workspace/.agent-workflow/state/shutdown/last-resume.sh
```

このscriptはworkerのresume確認・起動を行います。コメントで表示されるorchestrator commandは、worker起動後に別のtmux clientまたは別terminalで実行します。`needs_human`、stale、branch／PR不一致のtaskは自動再開されず、`resume`とmonitorを確認してから進めます。

## 困ったとき

worker paneを閉じてしまったら`@orch pane-restore [役目]`で作り直します。手で作ったpaneは`agent-workflow tag-pane <役目>`で印を付けます。CLIを起こし直すと、monitorが再開文を1回送ります。詳しくは[よく使うコマンド](commands.md)。

```bash
# session一覧
tmux list-sessions

# orchestratorが起動しているか
tmux list-sessions | grep agent-workflow-orchestrator

# 再開候補とwarning
bin/agent-workflow resume --workspace /path/to/workspace

# checkpointの削除候補だけ確認（削除しない）
bin/agent-workflow checkpoint prune --workspace /path/to/workspace --older-than 30d
```

`shutdown --terminate`はcheckpointを保存できない場合にsessionを終了しません。原因を直してから再実行してください。
