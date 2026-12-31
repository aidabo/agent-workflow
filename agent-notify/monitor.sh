#!/usr/bin/env bash
# monitor.sh — レビューとエージェントの状態ボード（status.py）を、作業用とは別の tmux セッションに開く。
# 下の pane はレビューの実況（../cross-review/live.sh）: 巡回の流れと、実行中のレビューの一歩一歩。
#
#   monitor.sh             セッションが無ければ作り、そこへ移る（tmux の中なら switch-client、外なら attach）
#   monitor.sh --detach    作るだけで移らない（start-agents.sh が使う）
#
# 作業用のセッションへは prefix + L（直前のセッション）で戻る。ボードは q で閉じる（セッションも消える）。
# 環境変数: AGENTS_MONITOR_SESSION（既定 agent-workflow-monitor）、
# AGENTS_MONITOR_REVIEW_LIVE_PERCENT（既定30、10〜50）
set -euo pipefail

detach=false
for arg in "$@"; do
  case "$arg" in
    --detach) detach=true ;;
    *) echo "Unknown argument: $arg" >&2; exit 1 ;;
  esac
done

script_dir="$(dirname "$(readlink -f "$0")")"
source "$script_dir/../cross-review/config.sh"
review_live_percent="${AGENTS_MONITOR_REVIEW_LIVE_PERCENT:-20}"
if [[ ! "$review_live_percent" =~ ^[0-9]+$ ]] || ((10#$review_live_percent < 10 || 10#$review_live_percent > 50)); then
  echo "Invalid AGENTS_MONITOR_REVIEW_LIVE_PERCENT: $review_live_percent (expected 10-50)" >&2
  exit 1
fi
workflow_workspace="${AGENT_WORKFLOW_WORKSPACE:-${AGENTS_PROJECT_ROOT:-$(pwd)}}"
if [[ -z "${AGENT_WORKFLOW_WORKSPACE:-}" && -z "${AGENTS_PROJECT_ROOT:-}" ]]; then
  search_dir="$workflow_workspace"
  while [[ "$search_dir" != "/" ]]; do
    if [[ -f "$search_dir/agents.yaml" && "$search_dir" != "$script_dir" ]]; then
      workflow_workspace="$search_dir"
      break
    fi
    search_dir="$(dirname "$search_dir")"
  done
  if [[ ! -f "$workflow_workspace/agents.yaml" ]]; then
    workflow_workspace="$(cd "$script_dir/../.." && pwd)"
  fi
fi
# Session name: AGENTS_MONITOR_SESSION, else workflow.yaml monitor_session, else agent-workflow-monitor.
session="${AGENTS_MONITOR_SESSION:-$("$script_dir/../bin/agent-workflow-config" --workspace "$workflow_workspace" --get monitor_session 2>/dev/null || true)}"
session="${session:-agent-workflow-monitor}"
workflow_state_root="${AGENT_WORKFLOW_STATE_ROOT:-}"
if [[ -z "$workflow_state_root" ]]; then
  workflow_state_root="$workflow_workspace/.agent-workflow/state"
fi
workflow_auto_advance="${AGENT_WORKFLOW_AUTO_ADVANCE:-1}"
if [[ -v AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS ]]; then
  workflow_auto_assign_agents="$AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS"
elif [[ -f "$workflow_state_root/auto-assign.disabled" ]]; then
  workflow_auto_assign_agents=""
else
  agents_config="$workflow_workspace/agents.yaml"
  if [[ -n "${AGENTS_YAML:-}" ]]; then
    agents_config="$AGENTS_YAML"
    if [[ ! -f "$agents_config" ]]; then
      echo "[monitor] WARNING: AGENTS_YAML does not exist; automatic assignment disabled." >&2
      agents_config=""
    fi
  elif [[ ! -f "$agents_config" ]]; then
    agents_config="$script_dir/agents.yaml"
  fi
  if [[ -z "$agents_config" ]]; then
    workflow_auto_assign_agents=""
  else
    workflow_auto_assign_agents="$(python3 - "$agents_config" "$(python3 "$script_dir/../src/agent_workflow/providers.py" names)" <<'PY'
import re
import sys

seen = []
providers = set(sys.argv[2].split())
try:
    lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
except (OSError, UnicodeDecodeError):
    lines = []
    print("", end="")
    raise SystemExit(0)
in_agent = False
brief_indent = None
for raw in lines:
    stripped = raw.strip()
    if not stripped or stripped.startswith("#"):
        continue
    indent = len(raw) - len(raw.lstrip())
    if stripped.startswith("- name:"):
        in_agent = True
        brief_indent = None
        continue
    if not in_agent:
        continue
    if stripped.startswith("brief:"):
        brief_indent = indent
        continue
    if brief_indent is not None and indent > brief_indent:
        continue
    match = re.match(r"^\s*cli:\s*(.*?)\s*$", raw)
    if not match:
        continue
    value = match.group(1).split(" #", 1)[0].strip().strip('"').strip("'")
    if value in providers and value not in seen:
        seen.append(value)
print(",".join(seen))
PY
    )"
  fi
fi
workflow_auto_notify_assignments="${AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS:-1}"
workflow_assignment_send_delay="${AGENT_WORKFLOW_ASSIGNMENT_SEND_DELAY:-0.3}"
workflow_env="AGENT_WORKFLOW_WORKSPACE=$(printf '%q' "$workflow_workspace")"
workflow_env+=" AGENT_WORKFLOW_MONITOR_SESSION=$(printf '%q' "$session")"
workflow_env+=" AGENT_WORKFLOW_AUTO_ADVANCE=$(printf '%q' "$workflow_auto_advance")"
workflow_env+=" AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS=$(printf '%q' "$workflow_auto_assign_agents")"
workflow_env+=" AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS=$(printf '%q' "$workflow_auto_notify_assignments")"
workflow_env+=" AGENT_WORKFLOW_ASSIGNMENT_SEND_DELAY=$(printf '%q' "$workflow_assignment_send_delay")"
workflow_env+=" CROSS_REVIEW_STATE_DIR=$(printf '%q' "$CROSS_REVIEW_STATE_DIR")"
for variable in CR_GH_RATE_LIMIT_BACKOFF_SECONDS CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS CR_GH_RATE_LIMIT_RESET_MAX_SECONDS; do
  value="${!variable:-}"
  [[ -z "$value" ]] || workflow_env+=" $variable=$(printf '%q' "$value")"
done
if [[ -n "$workflow_state_root" ]]; then
  workflow_env+=" AGENT_WORKFLOW_STATE_ROOT=$(printf '%q' "$workflow_state_root")"
fi

live_script="$script_dir/../cross-review/live.sh"
supervisor="$script_dir/monitor-supervisor.sh"
board_command="bash $(printf '%q' "$supervisor") python3 $(printf '%q' "$script_dir/status.py")"

if ! tmux has-session -t "=$session" 2>/dev/null; then
  board="$(tmux new-session -d -P -F '#{pane_id}' -s "$session" -n status -c "$workflow_workspace" "$workflow_env $board_command")"
  tmux select-pane -t "$board" -T "board"
  if [[ -f "$live_script" ]]; then
    live="$(tmux split-window -v -l "${review_live_percent}%" -P -F '#{pane_id}' -t "$board" -c "$workflow_workspace" "bash $(printf '%q' "$supervisor") bash $(printf '%q' "$live_script")")"
    tmux select-pane -t "$live" -T "review — live"
    tmux select-pane -t "$board"
  fi
  tmux set-window-option -t "$session:status" pane-border-status top >/dev/null
  tmux set-window-option -t "$session:status" pane-border-format ' #{pane_title} ' >/dev/null
  echo "[monitor] Created session '$session'."
else
  # Reconcile an existing session too. Restarting the board pane applies changed
  # auto-assign/advance settings without touching worker panes or live review.
  tmux set-environment -t "$session" AGENT_WORKFLOW_WORKSPACE "$workflow_workspace"
  tmux set-environment -t "$session" AGENT_WORKFLOW_STATE_ROOT "$workflow_state_root"
  tmux set-environment -t "$session" AGENT_WORKFLOW_AUTO_ADVANCE "$workflow_auto_advance"
  tmux set-environment -t "$session" AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS "$workflow_auto_assign_agents"
  tmux set-environment -t "$session" AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS "$workflow_auto_notify_assignments"
  tmux set-environment -t "$session" AGENT_WORKFLOW_ASSIGNMENT_SEND_DELAY "$workflow_assignment_send_delay"
  tmux set-environment -t "$session" CROSS_REVIEW_STATE_DIR "$CROSS_REVIEW_STATE_DIR"
  for variable in CR_GH_RATE_LIMIT_BACKOFF_SECONDS CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS CR_GH_RATE_LIMIT_RESET_MAX_SECONDS; do
    value="${!variable:-}"
    [[ -z "$value" ]] || tmux set-environment -t "$session" "$variable" "$value"
  done
  board="$(tmux list-panes -t "=$session:status" -F '#{pane_id} #{pane_title}' 2>/dev/null \
    | awk '$2 == "board" { print $1; exit }')"
  if [[ -n "$board" ]]; then
    tmux respawn-pane -k -t "$board" -c "$workflow_workspace" "$workflow_env $board_command"
    tmux select-pane -t "$board" -T "board"
  fi
  live="$(tmux list-panes -t "=$session:status" -F '#{pane_id} #{pane_title}' 2>/dev/null \
    | awk '$0 ~ / review — live$/ { print $1; exit }')"
  if [[ -n "$live" ]]; then
    tmux resize-pane -t "$live" -y "${review_live_percent}%" >/dev/null
  fi
fi

[[ "$detach" == true ]] && exit 0
if [[ -n "${TMUX:-}" ]]; then
  tmux switch-client -t "=$session"
else
  tmux attach -t "=$session"
fi
