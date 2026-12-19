import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _live_env_guard import LIVE_WORKFLOW_ENV, scrub_live_workflow_env  # noqa: E402
from agent_workflow.status import main  # noqa: E402

# Set only in the child test processes spawned below, so they run the probe but not the spawner.
CHILD_MARKER = "AGENT_WORKFLOW_LIVE_ENV_GUARD_CHILD"


def _top_module(line: str) -> str:
    return line.split()[1].split(".")[0].rstrip(",")


class LiveEnvGuardProbe(unittest.TestCase):
    """Writes state with only --workspace, exactly like the fixtures that leaked into the live state."""

    def test_status_with_workspace_only_writes_inside_workspace(self):
        # Checked before writing so a broken guard can never put this probe task into a live state.
        self.assertEqual([name for name in LIVE_WORKFLOW_ENV if name in os.environ], [])
        with tempfile.TemporaryDirectory() as workspace, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([
                "begin", "--workspace", workspace, "--agent", "codex", "--task-id", "task-a",
                "--phase", "coding", "--goal", "guard probe",
            ]), 0)
            self.assertTrue((Path(workspace) / ".agent-workflow/state/tasks/task-a.json").exists())


# Variables an agent pane is known to export (bin/agent-orchestrator-session, agent-notify/start-agents.sh, tmux).
# Listed here on their own, not taken from LIVE_WORKFLOW_ENV, so dropping one from the guard fails a test.
KNOWN_PANE_ENV = {
    "AGENT_WORKFLOW_STATE_ROOT": "/live/state", "AGENT_WORKFLOW_WORKSPACE": "/live", "WORKSPACE": "/live",
    "AGENT_WORKFLOW_HOME": "/live/11-agent-workflow", "AGENT_WORKFLOW_MONITOR_PANE_ID": "%9",
    "AGENT_ORCHESTRATOR_SESSION": "agents", "AGENTS_YAML": "/live/agents.yaml", "AGENTS_PROJECT_ROOT": "/live",
    "CROSS_REVIEW_HOME": "/live/cross-review", "AGENT_TOOLS_HOME": "/live/11-agent-workflow",
    "CLAWHIP_NOTIFY_STATE_ROOT": "/live/state", "CLAWHIP_NOTIFY_PROJECT_ROOT": "/live",
    "CLAWHIP_NOTIFY_SESSION": "agents", "CLAWHIP_NOTIFY_PANE_ID": "%1",
    "TMUX": "/tmp/tmux-1000/default,1,0", "TMUX_PANE": "%1",
}


class LiveEnvGuardTests(unittest.TestCase):
    def test_known_pane_variables_are_scrubbed(self):
        environ = dict(KNOWN_PANE_ENV, PATH="/usr/bin", CROSS_REVIEW_AGENT="codex")
        scrub_live_workflow_env(environ)
        self.assertEqual(environ, {"PATH": "/usr/bin", "CROSS_REVIEW_AGENT": "codex"})

    def test_scrub_removes_only_live_session_variables(self):
        environ = {name: "/live" for name in LIVE_WORKFLOW_ENV}
        environ["PATH"] = "/usr/bin"
        environ["CROSS_REVIEW_AGENT"] = "codex"
        removed = scrub_live_workflow_env(environ)
        self.assertEqual(sorted(removed), sorted(LIVE_WORKFLOW_ENV))
        self.assertEqual(environ, {"PATH": "/usr/bin", "CROSS_REVIEW_AGENT": "codex"})

    def test_every_test_module_imports_the_guard_first(self):
        modules = sorted((ROOT / "tests").glob("test_*.py")) + [ROOT / "cross-review/test_status.py"]
        for module in modules:
            with self.subTest(module=module.name):
                lines = module.read_text(encoding="utf-8").splitlines()
                guard = next((i for i, line in enumerate(lines)
                              if line.startswith(("import _live_env_guard", "from _live_env_guard import"))), None)
                self.assertIsNotNone(guard, "import _live_env_guard before any project import")
                project = next((i for i, line in enumerate(lines)
                                if line.startswith(("import ", "from ")) and _top_module(line) != "_live_env_guard"
                                and _top_module(line) not in sys.stdlib_module_names), len(lines))
                self.assertLess(guard, project)

    @unittest.skipIf(os.environ.get(CHILD_MARKER), "spawned probe run")
    def test_agent_pane_environment_never_reaches_live_state(self):
        module = Path(__file__).name
        invocations = {
            "dotted": ["-m", "unittest", f"tests.{Path(module).stem}.LiveEnvGuardProbe"],
            "path": ["-m", "unittest", f"tests/{module}"],
            "discover": ["-m", "unittest", "discover", "-s", "tests", "-p", module],
            "script": [f"tests/{module}"],
        }
        for label, argv in invocations.items():
            with self.subTest(invocation=label), tempfile.TemporaryDirectory() as live:
                live_state = Path(live) / "state"
                live_workspace = Path(live) / "workspace"
                live_state.mkdir()
                live_workspace.mkdir()
                # Everything a live pane exports; the location variables point at the "live" temp dirs.
                env = dict(os.environ, **KNOWN_PANE_ENV)
                env.update(AGENT_WORKFLOW_STATE_ROOT=str(live_state), CLAWHIP_NOTIFY_STATE_ROOT=str(live_state),
                           AGENT_WORKFLOW_WORKSPACE=str(live_workspace), WORKSPACE=str(live_workspace),
                           AGENTS_PROJECT_ROOT=str(live_workspace), CLAWHIP_NOTIFY_PROJECT_ROOT=str(live_workspace))
                env[CHILD_MARKER] = "1"
                result = subprocess.run([sys.executable, *argv], cwd=ROOT, env=env,
                                        capture_output=True, text=True, timeout=120, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Ran 0 tests", result.stderr)
                self.assertEqual(list(live_state.iterdir()), [])
                self.assertEqual(list(live_workspace.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
