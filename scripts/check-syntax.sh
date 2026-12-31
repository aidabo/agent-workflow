#!/usr/bin/env bash
set -euo pipefail

while IFS= read -r -d '' file; do
  bash -n "$file"
done < <(find agent-notify cross-review scripts tmux -type f -name '*.sh' -print0)

for file in bin/@orch bin/agent-orchestrator-provider bin/agent-orchestrator-deepseek bin/agent-start bin/agent-monitor bin/cross-review bin/agent-merge-gate bin/agent-merge-observe bin/agent-workflow bin/agent-orchestrator-session bin/agent-workflow-shutdown bin/agent-workflow-docs-pr bin/agent-workflow-record-pr; do
  bash -n "$file"
done

node --check agent-notify/hooks/native-hook.mjs
python3 -m py_compile $(find agent-notify cross-review scripts src tests -type f -name '*.py' | sort) bin/agent-branch-cleanup bin/agent-orchestrator bin/agent-orchestrator-adapter bin/agent-orchestrator-command bin/agent-orchestrator-controller bin/agent-orchestrator-fanout bin/agent-provider bin/agent-workflow-config
echo '[OK] shell/node/python syntax'
