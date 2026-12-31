#!/usr/bin/env bash
# pane-restore on a private tmux server: start 2 panes, close one, restore it, check its tag and CLI.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d)"; trap 'TMUX_TMPDIR=$T/sock tmux kill-server 2>/dev/null || true; rm -rf "$T"' EXIT
mkdir -p "$T/ws" "$T/sock" "$T/bin"
printf 'session: prt-agents\nagents:\n  - name: pane1\n    cli: claude\n    command: claude\n  - name: pane2\n    cli: none\n    role: shell\n' > "$T/ws/agents.yaml"
printf '#!/bin/sh\nexec sleep 1000\n' > "$T/bin/claude"; chmod +x "$T/bin/claude"
mkdir -p "$T/home"
export HOME="$T/home" TMUX_TMPDIR="$T/sock" AGENT_WORKFLOW_WORKSPACE="$T/ws" PATH="$T/bin:$PATH" AGENT_WORKFLOW_STATE_ROOT="$T/state"; unset TMUX
cd "$T/ws"
"$here/bin/agent-workflow" start --no-resume </dev/null >/dev/null 2>&1 || true      # ends at attach (no terminal)
gone="$(tmux list-panes -s -t prt-agents -F '#{pane_id} #{@aw_name}' | awk '$2=="pane1"{print $1}')"
tmux kill-pane -t "$gone"
out="$("$here/bin/@orch" pane-restore </dev/null 2>&1)"; grep -q "pane1（claude）を作り直します" <<< "$out"
sleep 1
panes="$(tmux list-panes -s -t prt-agents -F '#{@aw_name} #{@aw_role} #{@aw_provider} #{pane_current_command}')"; grep -qx "pane1 worker claude sleep" <<< "$panes"
out="$("$here/bin/@orch" pane-restore </dev/null 2>&1)"; grep -q "足りない pane はありません" <<< "$out"
out="$("$here/bin/@orch" pane-restore claude </dev/null 2>&1)"; grep -q "pane1 はもうあります" <<< "$out"
[[ "$(tmux list-panes -s -t prt-agents -F x | wc -l | tr -d ' ')" == 2 ]]       # no duplicate pane
out="$("$here/bin/@orch" pane-restore nosuch </dev/null 2>&1)" && exit 1; grep -q "ありません" <<< "$out"
# an old untagged pane hides which one is gone: ask, do not guess
tmux split-window -t prt-agents -c "$T/ws"
gone="$(tmux list-panes -s -t prt-agents -F '#{pane_id} #{@aw_name}' | awk '$2=="pane1"{print $1}')"; tmux kill-pane -t "$gone"
out="$("$here/bin/@orch" pane-restore </dev/null 2>&1)" && exit 1; grep -q "指定してください" <<< "$out"
out="$("$here/bin/@orch" pane-restore claude </dev/null 2>&1)"; grep -q "pane1（claude）を作り直します" <<< "$out"
echo "[OK] pane-restore"
