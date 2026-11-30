#!/usr/bin/env bash
# Restart a crashed monitor process without restarting the tmux session.
set -u

if (( $# == 0 )); then
  echo 'usage: monitor-supervisor.sh command [args...]' >&2
  exit 64
fi

failures=0
while true; do
  "$@"
  result=$?
  if (( result == 0 )); then
    exit 0
  fi
  failures=$((failures + 1))
  delay=$((failures * 3))
  (( delay > 30 )) && delay=30
  echo "[monitor] process exited ($result); restarting in ${delay}s" >&2
  sleep "$delay"
done
