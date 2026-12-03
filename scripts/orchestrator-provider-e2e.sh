#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
workspace="$(mktemp -d)"
session="orchestrator-provider-e2e-$$"
driver="orchestrator-provider-e2e-driver-$$"
providers="${ORCH_E2E_PROVIDERS:-claude,codex}"
timeout_seconds="${ORCH_E2E_TIMEOUT_SECONDS:-90}"
expected_count="$(tr ',' '\n' <<<"$providers" | sed '/^$/d' | wc -l | tr -d ' ')"
cleanup() {
  tmux kill-session -t "=$session" 2>/dev/null || true
  tmux kill-session -t "=$driver" 2>/dev/null || true
  rm -rf "$workspace"
}
trap cleanup EXIT

{
  echo "agents:"
  IFS=',' read -ra provider_list <<< "$providers"
  for provider in "${provider_list[@]}"; do
    printf '  - name: e2e-%s\n    cli: %s\n' "$provider" "$provider"
  done
} > "$workspace/agents.yaml"

tmux new-session -d -s "$driver" -c "$workspace" "unset AGENTS_YAML AGENT_WORKFLOW_STATE_ROOT; AGENT_ORCHESTRATOR_INITIAL_COMMAND=$(printf '%q' '@orch status') $(printf '%q' "$here/bin/agent-workflow") orchestrator start --workspace $(printf '%q' "$workspace") --session $(printf '%q' "$session")"
deadline=$(( $(date +%s) + timeout_seconds ))
while (( $(date +%s) < deadline )); do
  result_count=0
  if [[ -d "$workspace/.agent-workflow/state/orchestrator/results" ]]; then
    result_count="$(find "$workspace/.agent-workflow/state/orchestrator/results" -name '*.json' -print | wc -l | tr -d ' ')"
  fi
  if (( result_count >= expected_count )); then
    succeeded_count="$(python3 - "$workspace" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1]) / ".agent-workflow/state/orchestrator/results"
items = [json.loads(path.read_text()) for path in root.glob("*.json")]
actors = {item.get("actor") for item in items if item.get("state") == "succeeded"}
expected = {value.strip() for value in __import__("os").environ.get("ORCH_E2E_PROVIDERS", "claude,codex").split(",") if value.strip()}
print(len(items) if actors == expected and all(item.get("state") == "succeeded" for item in items) else -1)
PY
    )"
    if (( succeeded_count == expected_count )); then
      echo "provider E2E passed: $succeeded_count/$expected_count succeeded results"
      find "$workspace/.agent-workflow/state/orchestrator/results" -name '*.json' -print
      exit 0
    fi
  fi
  sleep 2
done
echo "provider E2E failed: expected $expected_count results, got $result_count" >&2
find "$workspace/.agent-workflow/state/orchestrator" -maxdepth 3 -type f -print >&2 || true
for result in "$workspace/.agent-workflow/state/orchestrator/results"/*.json; do
  [[ -f "$result" ]] || continue
  echo "--- result: $result ---" >&2
  cat "$result" >&2
done
while IFS=$'\t' read -r pane_id provider; do
  case "$provider" in
    *claude*|*codex*|*deepseek*) echo "--- $provider ($pane_id) ---" >&2; tmux capture-pane -p -t "$pane_id" -S -20 2>/dev/null >&2 || true ;;
  esac
done < <(tmux list-panes -t "=$session" -F '#{pane_id}\t#{@aw_provider}' 2>/dev/null || true)
exit 1
