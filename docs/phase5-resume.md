# Phase 5：checkpoint／resume

checkpoint保存、resume候補表示、再起動時の安全なpane再開、完了taskのcheckpoint pruneを提供する。checkpoint履歴の自動pruneは行わない。

## 目的

tmux detach、tmux server停止、マシン再起動後でも、agentが前回のtaskを安全に再開できるようにする。

現在、task JSON・PR・review reportは保存されるが、pane内agentの会話と「次に何をするか」はプロセス終了後に失われる。Phase 5では、会話そのものを復元するのではなく、再開に必要な作業状態をcheckpointとして保存する。

```mermaid
flowchart LR
  A[agentがtask実行] --> C[checkpoint保存]
  C --> R[tmux/マシン再起動]
  R --> S[agent-workflow resume]
  S --> V{branch・PR・task確認}
  V --> P[resume prompt生成]
  P --> H[CLI再起動時はmonitorがpaneへ送る<br/>ほかは人が再開]
```

## 保存場所

```text
<workspace>/.agent-workflow/state/tasks/<task-id>.json
<workspace>/.agent-workflow/state/agents/<agent>.json
<workspace>/.agent-workflow/state/checkpoints/<task-id>.json
```

checkpointはtask stateと同じworkspaceに置く。旧`10-agent-tools`のstateやreportとは共有しない。
directoryは`0700`、fileは`0600`を維持する。

## checkpointの内容

```json
{
  "schema_version": 1,
  "task_id": "runner-001",
  "agent": "codex",
  "workspace": "${WORKSPACE}",
  "checkpoint_at": "2026-11-23T12:00:00+00:00",
  "phase": "coding",
  "task_status": "in_progress",
  "state": "busy",
  "goal": "runnerの構成を修正する",
  "repo": "aidabo/example",
  "repo_dir": "${WORKSPACE}/example",
  "branch": "feat/runner-config",
  "head_sha": "0123456789abcdef0123456789abcdef01234567",
  "pr": 123,
  "test": {"status": "passed", "summary": "unit tests"},
  "review": {"status": "changes_requested", "summary": "review指摘を修正する", "head_sha": "0123456789abcdef0123456789abcdef01234567", "updated_at": "2026-11-23T12:00:00+00:00"},
  "next_action": "レビュー指摘の中2件を修正する",
  "references": ["docs/deploy/", "images/Screenshot_20.png"]
}
```

秘密値、token、password、`.env`の内容は保存しない。`next_action`と`references`にも既存の`reject_secret`相当の検査を適用する。referencesは`context-and-references.md`のdeny-by-default方針を再利用し、workspace/repository相対pathだけを保存する。

## command設計

`ASSIGNMENT_ID` は割り当て通知または `resume` 出力から取得します。割り当てを経ずに開始した旧形式 task では `--assignment-id` を省きます。

```bash
bin/agent-workflow checkpoint \
  --workspace "$PWD" --agent codex --task-id runner-001 --assignment-id "$ASSIGNMENT_ID" \
  --next-action "レビュー指摘を修正してtestする"

bin/agent-workflow resume --workspace "$PWD"
```

マシン再起動などでagent sessionを終了する場合は、次のcommandがcheckpointを保存してからworker／orchestrator sessionを終了し、次回起動commandを表示する。

```bash
bin/agent-workflow shutdown --terminate --workspace "$WORKSPACE"
```

画面だけを離れてagentを継続させる場合は`bin/agent-workflow shutdown --detach`を使う。`--terminate`はcheckpoint保存に失敗した場合、sessionを終了せずに停止する。成功時のresume commandは`<state-root>/shutdown/last-resume.sh`へ保存される。orchestrator内のmonitor paneはorchestratorと一緒に終了し、別途起動したmonitor sessionは既定では残る。別monitor sessionは`--include-monitor`を付けた場合だけ終了する。

`last-resume.sh`はworkerのresume確認・起動を行い、orchestratorの起動commandはコメント付きで表示する。workerが起動した後、別のtmux clientで表示されたorchestrator commandを実行する。

`checkpoint`はtaskの現在状態を読み、branch、PR、test、review、next actionを保存する。taskのphaseやstatusを勝手に変更しない。
`review.head_sha`はレビュー対象のhead、top-level `head_sha`は現在のtask headであり、異なる場合は再レビューが必要である。
taskのcommitを記録する`status begin/update/test/end --commit`には、`git rev-parse HEAD`で得た完全SHAを渡す。短縮SHAを混ぜると同一commitでも不一致warningになる。

monitorの`advance`がPRのMERGEDを検出してtaskをdoneへ進める場合は、同じ処理でfinal checkpointも保存する。
final checkpointは`phase/state/task_status=done`、merge時刻、merge commitを記録し、再開不要であることを明示する。
checkpoint保存に失敗してもmerge済みtaskを未完了へ戻さず、`advance`のwarningへ理由を出す。
担当agentがないmerge済みtaskはfinal checkpointを更新せず、同じwarningへ記録する。done taskは`resume`候補にならず、final checkpointは監査と明示的なpruneのために保持する。

`resume`は次を出力する。

- staleまたは未完了task一覧
- 最終checkpoint時刻
- branch、PR、test状態
- 未完了のnext action
- agent paneへ渡すresume prompt
- branch・PR・workspaceの不一致warning

review headの不一致warningが出た場合は、現在のheadでcross-reviewを再実行してから作業を再開する。

`resume`単体は表示・prompt生成のみである。`bin/agent-workflow agent` / `start` は新しいtmux sessionを作るときに`resume`を実行し、警告のない候補に限って、agent名（通常は`cli`名）に一致するpaneへpromptを自動投入する。既存sessionへの再接続時は二重投入しない。`--no-resume`で自動投入を無効化できる。

resumeのJSON出力例：

```json
{
  "resume_candidates": [
    {
      "task_id": "runner-001",
      "phase": "coding",
      "task_status": "in_progress",
      "state": "stale",
      "branch": "feat/runner-config",
      "pr": 123,
      "head_sha": "0123456789abcdef0123456789abcdef01234567",
      "next_action": "レビュー指摘の中2件を修正する",
      "warning": ["task state is stale; human confirmation required"],
      "prompt": "同じbranchの未完了作業から続けてください。新しいPRや重複pushは作らないでください。"
    }
  ],
  "errors": []
}
```

## checkpointサイズとcleanup

monitorにはtaskごとに次を表示する。

```text
checkpoint 12KB · 4m ago
```

checkpointの内容を毎回読み込まず、file sizeとmtimeだけを取得する。既定のwarning閾値は`512KB`とし、超過した場合は`checkpoint oversized`を表示する。checkpointには大きなログやdiffを保存せず、test logやPR URLなどの参照だけを保存する。

初期実装ではtaskごとに最新checkpointを1件だけ保持する。古いcheckpointは、taskが`done`であることを確認し、未完了・不明・壊れたtaskを除外したdry-run結果を確認してから明示的に削除する。判定基準はcheckpoint fileのmtimeである。

```bash
# まず削除候補だけ表示
bin/agent-workflow checkpoint prune --workspace "$WORKSPACE" --older-than 30d

# 内容を確認してから削除
bin/agent-workflow checkpoint prune --workspace "$WORKSPACE" --older-than 30d --apply
```

自動削除は行わない。done taskのcheckpointも、最初は人が確認してから削除する。

## 再起動後の運用

```bash
cd "${WORKSPACE}/11-agent-workflow"
export AGENT_WORKFLOW_WORKSPACE="${WORKSPACE}"

bin/agent-workflow agent
bin/agent-workflow monitor
```

`agent`起動時に各agentへ次の情報が自動投入される。

```text
task_id / phase / status / branch / PR / head
last test / last review / checkpoint_at
next action
```

再開promptを受け取った担当agentは、作業を再開する前に前セッションの作業内容と未完了の`next action`、
自分が担当したPR・commit・review結果・未push変更を確認する。さらに対象workspaceの`docs/**`、
`AGENTS.md`などのルール文書、`agent-context.json`（存在する場合）のread-only解決結果、task JSONと
checkpointを確認する。これらの内容に矛盾がある場合は編集・pushせず、`needs_human`として報告する。

`agent-context.json`は参照解決用の設定であり、再開時にも編集してはならない。再開promptは会話履歴を
復元するものではないため、前セッションの判断を推測せず、PR・review・docs・contextの現在の記録を
確認してから作業を続ける。

新規assignmentのworkerも同じ確認を行う。assignment notificationを受け取ったら、対象repositoryの
`docs/**`、`AGENTS.md`などのルール文書、task/checkpoint、git status・branch・HEAD、既存PR・review・
未push変更を確認する。既存PRや同じ目的のbranch/worktreeを再利用し、plan approve、task assign、merge、
未merge・未push・未確認・他task利用中・remote保持方針不明のbranch/worktree削除は実行しない。不明点や記録間の矛盾は
`needs_human`として報告する。

branch、PR、head、review、human確認状態に警告があるtaskは自動投入せず、`resume`出力とmonitorで確認する。自動投入後もagentは通常のheartbeat、test、checkpoint、end更新を行う。

## 状態別の扱い

| phase | task_status | state | resume時の扱い |
|---|---|---|---|
| `docs` / `docs_review` | `planned` / `ready` / `in_progress` / `ready_for_review` | `busy` / `waiting_user` / `stale` | staleなら人が確認して再開 |
| `docs_human_review` | `ready_for_review` | `waiting_user` / `needs_human` | 人の確認を待つ |
| `assigned` / `coding` | `ready` / `in_progress` | `busy` / `stale` | branchと未commit変更を確認して再開 |
| `test` | `in_progress` | `busy` / `blocked` / `stale` | test結果を確認して再開 |
| `code_review` | `ready_for_review` | `busy` / `waiting_user` / `stale` | PR・最新head・inboxを確認 |
| `code_human_review` | `ready_for_review` | `waiting_user` / `needs_human` | 人のmerge判断を待つ |
| any | `needs_human` | `needs_human` / `blocked` / `stale` | 自動再開しない |
| `done` | `done` | `done` | resume対象外 |

branch消失、PRのclosed/merged、workspace不一致はphase/stateとは別の外部warningとして扱い、taskを自動変更しない。

## 将来の拡張

checkpoint/resumeが安定した後に、明示的な`--auto-resume`を検討する。ただし次を満たす場合だけにする。

- 同じtaskを実行するagentがいない
- branchとworkspaceが一致する
- PRがopenである
- 未commit変更がない、またはcheckpoint時点との差分を人が確認済み
- `needs_human`ではない
- 人がauto-resumeを有効にしている

agentの会話履歴を完全復元することや、マシン再起動直後に全agentを無条件で起動することは初期範囲に含めない。
