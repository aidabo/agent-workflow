#!/usr/bin/env bash
# 通し試験（偽の agent）: 本物の tmux・controller・monitor で、計画承認のあと人の操作なしに
# task が割り当て・送信・完了まで進むかを確かめる。AI は使わず、GitHub の PR 一覧も読まない（monitor の残り回数表示の gh api rate_limit だけ）。
#   scripts/e2e-fake.sh [待つ秒数=300]
# 終わると自分の tmux session と一時フォルダを消す。成功で exit 0。
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; home="$(dirname "$here")"
wait_seconds="${1:-300}"
tmp="$(mktemp -d)"; ws="$tmp/aw-e2e-$$"; mkdir -p "$ws" "$tmp/bin"
workers="aw-e2e-workers-$$"; orch="$(basename "$ws")-agent-workflow-orchestrator"
log="$tmp/e2e.log"; : > "$log"
cleanup() { tmux kill-session -t "=$workers" 2>/dev/null || true; tmux kill-session -t "=$orch" 2>/dev/null || true
            [[ "${KEEP:-0}" == 1 ]] && echo "残した: $tmp" || rm -rf "$tmp"; }
trap cleanup EXIT
# この試験の state だけを使う（呼んだシェルの legacy などの変数を持ち込まない）
export AGENT_WORKFLOW_WORKSPACE="$ws" AGENT_WORKFLOW_STATE_ROOT="$ws/.agent-workflow/state"
unset AGENTS_YAML AGENT_WORKFLOW_CONFIG AGENT_WORKFLOW_AUTO_ADVANCE AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS \
      AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS AGENT_WORKFLOW_ORCH_TICK_INTERVAL
# cross-review は空の設定と一時フォルダ: monitor が本物の REPOS の PR を gh で読んだり、共有キャッシュに書いたりしない
printf 'REPOS=()\n' > "$tmp/cross-review.sh"
export CROSS_REVIEW_CONFIG="$tmp/cross-review.sh" CROSS_REVIEW_STATE_DIR="$tmp/cr-state" CROSS_REVIEW_LEGACY_STATE_DIR="$tmp/cr-legacy"
as="$home/bin/agent-status"
for name in claude codex; do printf '#!/bin/sh\nexec python3 %q "$@"\n' "$here/e2e/fake_worker.py" > "$tmp/bin/$name"; chmod +x "$tmp/bin/$name"; done
printf 'agents:\n  - name: shell\n    cli: none\n' > "$tmp/agents-orch.yaml"

# 人の操作 1: 計画を作って承認（task c は a が終わってから）
$as plan-create --workspace "$ws" --plan-id plan-e2e --title E2E --requirement "通し試験" >/dev/null
$as task-create --workspace "$ws" --task-id task-a --plan-id plan-e2e --summary a --goal g >/dev/null
$as task-create --workspace "$ws" --task-id task-b --plan-id plan-e2e --summary b --goal g >/dev/null
$as task-create --workspace "$ws" --task-id task-c --plan-id plan-e2e --summary c --goal g --depends-on task-a >/dev/null
$as plan-approve --workspace "$ws" --plan-id plan-e2e >/dev/null

# 偽の agent 2 つ（workspace の中の pane）と、本物の controller・monitor
for name in claude codex; do
  line="cd $(printf %q "$ws"); export PATH=$(printf %q "$tmp/bin"):\$PATH AGENT_WORKFLOW_PROVIDER=$name AGENT_WORKFLOW_WORKSPACE=$(printf %q "$ws") AGENT_WORKFLOW_STATE_ROOT=$(printf %q "$AGENT_WORKFLOW_STATE_ROOT") AW_BIN=$(printf %q "$as") E2E_LOG=$(printf %q "$log"); clear; $name"
  if [[ "$name" == claude ]]; then tmux new-session -d -s "$workers" -c "$ws"; tmux send-keys -t "=$workers:" "$line" C-m
  else pane="$(tmux split-window -h -P -F '#{pane_id}' -t "=$workers:" -c "$ws")"; tmux send-keys -t "$pane" "$line" C-m; fi
done
# controller は session で、monitor は上の切り離した設定のまま自分で起動する
AGENTS_YAML="$tmp/agents-orch.yaml" "$home/bin/agent-orchestrator-session" --workspace "$ws" --with-agents --detach >/dev/null
monitor="$(tmux split-window -v -P -F '#{pane_id}' -t "=$workers:" -c "$ws")"
tmux set-option -p -t "$monitor" @aw_role monitor
tmux send-keys -t "$monitor" "export CROSS_REVIEW_CONFIG=$(printf %q "$CROSS_REVIEW_CONFIG") CROSS_REVIEW_STATE_DIR=$(printf %q "$CROSS_REVIEW_STATE_DIR") CROSS_REVIEW_LEGACY_STATE_DIR=$(printf %q "$CROSS_REVIEW_LEGACY_STATE_DIR") AGENT_WORKFLOW_WORKSPACE=$(printf %q "$ws") AGENT_WORKFLOW_STATE_ROOT=$(printf %q "$AGENT_WORKFLOW_STATE_ROOT") AGENT_WORKFLOW_MONITOR_PANE_ID=$monitor; python3 $(printf %q "$home/agent-notify/status.py")" C-m

start=$(date +%s)
while (( $(date +%s) - start < wait_seconds )); do
  done_count=$(for t in a b c; do python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(d.get('task_status'))" "$AGENT_WORKFLOW_STATE_ROOT/tasks/task-$t.json"; done | grep -c '^done$' || true)
  (( done_count == 3 )) && break
  sleep 5
done
echo "経過 $(( $(date +%s) - start )) 秒"
cat "$log"
for t in a b c; do python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(sys.argv[2], d.get('agent'), d.get('task_status'))" "$AGENT_WORKFLOW_STATE_ROOT/tasks/task-$t.json" "task-$t"; done
if (( done_count != 3 )); then echo "NG: ${wait_seconds} 秒で 3 task が終わらなかった（done ${done_count}）"; exit 1; fi
if ! grep -q "received task-c" "$log"; then echo "NG: 3 task は done だが、task-c が pane に送られた記録が無い"; exit 1; fi
echo "OK: 計画承認のあと人の操作なしで 3 task 完了"
