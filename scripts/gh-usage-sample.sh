#!/usr/bin/env bash
# S7（計画 #260）: GitHub API の使用量を測る。`gh api rate_limit` は使用量に数えられない。
#   nohup scripts/gh-usage-sample.sh [間隔秒=300] [回数=288] 2>> gh-usage.log &   # 5 分ごと 24 時間
#   scripts/gh-usage-sample.sh --summary                     # 1 時間あたりの使用量を表にする
set -euo pipefail
out="${GH_USAGE_CSV:-$HOME/.cache/agent-workflow/gh-usage.csv}"
mkdir -p "$(dirname "$out")"
if [[ "${1:-}" == "--summary" ]]; then
  exec python3 "$(dirname "$(readlink -f "$0")")/gh_usage_summary.py" "$out"
fi
interval="${1:-300}"; count="${2:-288}"
[[ -s "$out" ]] || echo "time,core_used,core_limit,core_reset,graphql_used,graphql_limit,graphql_reset" > "$out"
for ((i = 0; i < count; i++)); do
  err="$(mktemp)"
  if row="$(gh api rate_limit --jq '[now, .resources.core.used, .resources.core.limit, .resources.core.reset, .resources.graphql.used, .resources.graphql.limit, .resources.graphql.reset] | map(tostring) | join(",")' 2>"$err")" && [[ "$row" =~ ^[0-9]+(\.[0-9]+)?(,[0-9]+(\.[0-9]+)?){6}$ ]]; then
    echo "$row" >> "$out"   # stdout only: warnings on stderr never reach the CSV
  else
    echo "$(date '+%F %T') rate_limit failed: $(tr '\n' ' ' < "$err") ${row//$'\n'/ }" >&2   # 抜けとして --summary に出る
  fi
  rm -f "$err"
  (( i + 1 < count )) && sleep "$interval"
done
