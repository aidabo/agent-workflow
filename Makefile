.PHONY: test check migration-check behavior-lock merge-gate-help merge-observe-help

test:
	for test in tests/test_*.py; do env -u AGENT_WORKFLOW_STATE_ROOT python3 -m unittest "$$test" -v || exit 1; done
	env -u AGENT_WORKFLOW_STATE_ROOT python3 -m unittest cross-review/test_status.py -v

check: test
	bash scripts/check-syntax.sh
	if command -v tmux >/dev/null; then bash scripts/pane-restore-smoke.sh; fi

migration-check:
	bash scripts/check-copy-manifest.sh

behavior-lock:
	bash scripts/behavior-lock.sh

merge-gate-help:
	bin/agent-merge-gate --help

merge-observe-help:
	bin/agent-merge-observe --help
