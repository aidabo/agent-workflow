#!/usr/bin/env bash
# Restart a crashed monitor process without restarting the tmux session.
set -u

if (( $# == 0 )); then
  echo 'usage: monitor-supervisor.sh command [args...]' >&2
  exit 64
fi

failures=0
cleanup_review_live() {
  local session="${AGENT_WORKFLOW_MONITOR_SESSION:-}"
  [[ -n "$session" ]] || return 0
  command -v tmux >/dev/null 2>&1 || return 0
  local live
  live="$(tmux list-panes -t "=$session:status" -F '#{pane_id} #{pane_title}' 2>/dev/null \
    | awk '$0 ~ / review — live$/ { print $1; exit }')"
  [[ -z "$live" ]] || tmux kill-pane -t "$live" 2>/dev/null || true
}
while true; do
  "$@"
  result=$?
  if (( result == 0 )); then
    cleanup_review_live
    exit 0
  fi
  failures=$((failures + 1))
  delay=$((failures * 3))
  (( delay > 30 )) && delay=30
  echo "[monitor] process exited ($result); restarting in ${delay}s" >&2
  sleep "$delay"
done
