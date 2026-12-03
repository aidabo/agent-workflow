# agent-workflow紹介動画 台本・撮影手順

## 目的

任意の開発workspaceで、Claude／DeepSeek／Codexをtmuxから協調実行し、task・monitor・checkpoint／resumeまで一つのworkflowで扱えることを、90秒程度で伝える。

この台本は実装済みの操作だけを使う。API key、prompt全文、repositoryの秘密情報、個人のhome pathは画面に出さない。

## 動画の前提

- 長さ：75〜90秒
- 画面：tmuxを主体にした16:9録画
- 音声：日本語ナレーション＋短いテロップ
- 実演workspace：動画専用の一時workspaceを使う
- provider：Claude／Codex／DeepSeek。DeepSeekは再発行済みkeyをshell環境から読む
- 撮影前確認：録画しない別workspaceで`ORCH_E2E_PROVIDERS=claude,codex,deepseek scripts/orchestrator-provider-e2e.sh`を実行し、tmux sessionが既存作業と分離されていること

## 構成

| 時間 | 画面 | ナレーション／テロップ |
|---:|---|---|
| 0–7秒 | タイトルカード。tmuxの3 paneとmonitorの静止画 | 「agent-workflow。AI agentを、開発workflowとして安全につなぐ。」 |
| 7–18秒 | workspace rootと`agents.yaml`、続けて起動command | 「特定のフォルダに固定されず、任意の開発workspaceから始められます。」 |
| 18–32秒 | worker sessionのClaude／DeepSeek／Codex pane | 「workerは実作業を担当します。agent同士の役割とworkspaceを分けて動かします。」 |
| 32–44秒 | orchestrator sessionのcontroller／provider／monitor pane | 「orchestratorはcommandをqueueへ受け付け、状態を一つずつ安全に処理します。」 |
| 44–57秒 | provider paneで`@orch status`、`@orch tasks`。result JSONは一部だけ表示 | 「statusやtask確認は`@orch`から。assignなどの変更操作は明示的に実行します。」 |
| 57–68秒 | monitorのtask一覧。`a`、`j/k`、`g/G`を短く操作 | 「monitorでは未割当・待機taskの表示を切り替え、完了taskを含む一覧をスクロールできます。」 |
| 68–80秒 | `shutdown --terminate`の出力とcheckpoint、`last-resume.sh` | 「終了時はactive taskをcheckpointへ保存。失敗した場合はsessionを止めません。」 |
| 80–90秒 | 再起動後の`resume`と、最後に全体構成 | 「再起動後はresumeから再開。人が確認できる境界を残したまま、開発を続けられます。」 |

## 撮影コマンド

画面に出すworkspace pathは、実際の個人pathではなく動画用の短いpathにする。

```bash
export WORKSPACE=/tmp/agent-workflow-demo
export WORKFLOW_HOME=/path/to/11-agent-workflow
: "${DEEPSEEK_API_KEY:?shell環境で新しいDeepSeek API keyを設定してから実行してください}"
export DEEPSEEK_LAUNCHER="$WORKFLOW_HOME/bin/agent-orchestrator-deepseek"

[[ ! -e "$WORKSPACE" ]] || { echo "既に存在するworkspaceなので中止します: $WORKSPACE" >&2; exit 1; }

mkdir -p "$WORKSPACE"
git -C "$WORKSPACE" init -q
cat > "$WORKSPACE/agents.yaml" <<EOF
agents:
  - name: demo-claude
    cli: claude
  - name: demo-deepseek
    cli: deepseek
  - name: demo-codex
    cli: codex
EOF

cd "$WORKSPACE"
export AGENTS_PROJECT_ROOT="$WORKSPACE"
export AGENTS_YAML="$WORKSPACE/agents.yaml"
"$WORKFLOW_HOME/bin/agent-workflow" check
ORCH_E2E_PROVIDERS=claude,codex,deepseek ORCH_E2E_TIMEOUT_SECONDS=180 \
  "$WORKFLOW_HOME/scripts/orchestrator-provider-e2e.sh"
"$WORKFLOW_HOME/bin/agent-workflow" agent orch
```

worker pane内でorchestratorの確認を行う。

```bash
@orch status
@orch tasks
@orch task task-demo-001
```

monitorの操作テロップは次の順で短く表示する。

```text
a       未割当・待機taskの表示切替
j / k   taskスクロール
g / G   先頭・末尾
r       更新
q       終了
```

終了場面は実際の作業taskを使わず、動画用の一時workspaceで行う。起動時と同じ`AGENTS_PROJECT_ROOT`を使う。

```bash
"$WORKFLOW_HOME/bin/agent-workflow" shutdown --terminate --workspace "$WORKSPACE"
```

画面だけ離れる場面を入れる場合は、terminateとは別カットで次を表示する。

```bash
"$WORKFLOW_HOME/bin/agent-workflow" shutdown --detach
```

撮影終了後、sessionを終了して内容を確認してから、動画専用workspaceだけを削除する。

```bash
"$WORKFLOW_HOME/bin/agent-workflow" shutdown --terminate --workspace "$WORKSPACE"
rm -rf -- "$WORKSPACE"
```

## ナレーション全文

「agent-workflowは、Claude、DeepSeek、CodexなどのAI agentを、tmux上の開発workflowとしてつなぎます。

workspaceは固定されません。`agents.yaml`でagentを設定し、`agent orch`でworkerとorchestratorを起動します。

workerは実作業、orchestratorはcommandの受付と状態管理を担当します。provider paneから`@orch status`や`@orch tasks`を確認し、変更操作は明示的に実行します。

monitorでは、進行中task、待機task、完了taskを一つの画面で確認できます。未割当・待機taskの表示だけを切り替えられます。

作業を終えるときは、画面だけ離れるdetachと、checkpointを保存してsessionを終了するterminateを選べます。

マシンを再起動しても、resumeからcheckpointを確認して作業を続けられます。

AIを増やすことより、役割、状態、確認点をつないで、開発を安全に前へ進めること。それがagent-workflowです。」

## 撮影後チェック

- [ ] API key、token、private repository名、個人home pathが映っていない
- [ ] workerとorchestratorのsession名が画面で区別できる
- [ ] `@orch`のread commandとmutation commandを混同していない
- [ ] monitorの`a`が「完了taskの表示切替」ではないことを誤説明していない
- [ ] `shutdown --terminate`がcheckpoint保存後に終了する説明になっている
- [ ] DeepSeekを旧credential入りlauncherで起動していない
- [ ] 画面の最後に公式docsへのリンクを表示する

## 画面テロップの最終行

```text
任意のworkspaceで、起動・実行・確認・停止・再開をひとつにつなぐ
agent-workflow
```
