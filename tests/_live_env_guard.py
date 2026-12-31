"""Detach the test process from a live agent-workflow session.

Agent panes started by ``bin/agent-orchestrator-session`` / ``agent-notify/start-agents.sh``
export variables that point at the real workspace, state root and tmux session.
``status.state_root()`` prefers ``AGENT_WORKFLOW_STATE_ROOT`` over ``--workspace``, so a
test that passes only ``--workspace <tmp>`` would write fixture tasks into the live state
and the orchestrator would deliver them to real agents.

Every test module imports this module before anything else, so the variables are removed
from ``os.environ`` (and from every subprocess the tests spawn) however the suite is run:
``make test``, ``python3 -m unittest tests.test_x``, ``python3 -m unittest tests/test_x.py``,
``python3 -m unittest discover -s tests -p <pattern>``, ``python3 tests/test_x.py`` or
``cross-review/test_status.py``. New test modules must import it first as well;
``tests/test_live_env_guard.py`` enforces that. Tests that need one of these variables set it themselves
with ``patch.dict(os.environ, ...)``.
"""
import os
import tempfile

LIVE_WORKFLOW_ENV = (
    "AGENT_WORKFLOW_STATE_ROOT",
    "AGENT_WORKFLOW_WORKSPACE",
    "AGENT_WORKFLOW_HOME",
    "AGENT_WORKFLOW_CONFIG",
    "AGENT_WORKFLOW_MONITOR_PANE_ID",
    # Not paths but runtime switches of the live session: tests run with the defaults and set them
    # explicitly with patch.dict when they need them, so keep these scrubbed too.
    "AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS",
    "AGENT_WORKFLOW_AUTO_ADVANCE",
    "AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS",
    "AGENT_WORKFLOW_ASSIGNMENT_SEND_DELAY",
    "AGENT_ORCHESTRATOR_SESSION",
    "AGENT_ORCHESTRATOR_INITIAL_COMMAND",
    "AGENTS_YAML",
    "AGENTS_PROJECT_ROOT",
    "AGENTS_SESSION",
    "AGENTS_MONITOR_SESSION",
    "AGENT_WORKFLOW_MONITOR_SESSION",
    "WORKSPACE",
    "CROSS_REVIEW_CONFIG",
    "CROSS_REVIEW_STATE_DIR",
    "CROSS_REVIEW_HOME",
    "AGENT_TOOLS_HOME",
    "CLAWHIP_NOTIFY_STATE_ROOT",
    "CLAWHIP_NOTIFY_PROJECT_ROOT",
    "CLAWHIP_NOTIFY_SESSION",
    "CLAWHIP_NOTIFY_PANE_ROLE",
    "CLAWHIP_NOTIFY_PANE_TARGET",
    "CLAWHIP_NOTIFY_PANE_ID",
    "CLAWHIP_NOTIFY_PANE_TITLE",
    "CLAWHIP_NOTIFY_WINDOW_INDEX",
    "CLAWHIP_NOTIFY_PANE_INDEX",
    # tmux sets these in every pane. agent-notify/status.py treats TMUX_PANE as the monitor pane and
    # bin/agent-workflow-shutdown checks TMUX, so a live pane would change what those tests see.
    "TMUX",
    "TMUX_PANE",
    # Who the running agent is (llm_identity.py): tests run in a claude pane must not be taken for claude.
    "AGENT_WORKFLOW_PROVIDER",
    "CLAUDECODE",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
)


def scrub_live_workflow_env(environ=os.environ) -> list[str]:
    """Remove live-session variables; return the names that were present."""
    removed = [name for name in LIVE_WORKFLOW_ENV if name in environ]
    removed += [name for name in list(environ) if name.startswith("CODEX_")]   # codex marks its children
    for name in removed:
        del environ[name]
    return removed


scrub_live_workflow_env()
# GitHub API guard tests and mocked GH callers must never read or mutate the
# developer's real cross-review cooldown/lock files.
os.environ.pop("CR_STATE_DIR", None)
_TEST_CROSS_REVIEW_STATE = tempfile.TemporaryDirectory(prefix="agent-workflow-test-cross-review-")
os.environ["CR_STATE_DIR"] = _TEST_CROSS_REVIEW_STATE.name
