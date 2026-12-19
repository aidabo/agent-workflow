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


class LiveEnvGuardProbe(unittest.TestCase):
    """Writes state with only --workspace, exactly like the fixtures that leaked into the live state."""

    def test_status_with_workspace_only_writes_inside_workspace(self):
        with tempfile.TemporaryDirectory() as workspace, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([
                "begin", "--workspace", workspace, "--agent", "codex", "--task-id", "task-a",
                "--phase", "coding", "--goal", "guard probe",
            ]), 0)
            self.assertTrue((Path(workspace) / ".agent-workflow/state/tasks/task-a.json").exists())
        self.assertEqual([name for name in LIVE_WORKFLOW_ENV if name in os.environ], [])


class LiveEnvGuardTests(unittest.TestCase):
    def test_scrub_removes_only_live_session_variables(self):
        environ = {name: "/live" for name in LIVE_WORKFLOW_ENV}
        environ["PATH"] = "/usr/bin"
        environ["CROSS_REVIEW_AGENT"] = "codex"
        removed = scrub_live_workflow_env(environ)
        self.assertEqual(sorted(removed), sorted(LIVE_WORKFLOW_ENV))
        self.assertEqual(environ, {"PATH": "/usr/bin", "CROSS_REVIEW_AGENT": "codex"})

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
                env = dict(os.environ, AGENT_WORKFLOW_STATE_ROOT=str(live_state),
                           AGENT_WORKFLOW_WORKSPACE=str(live_workspace), WORKSPACE=str(live_workspace))
                env[CHILD_MARKER] = "1"
                result = subprocess.run([sys.executable, *argv], cwd=ROOT, env=env,
                                        capture_output=True, text=True, timeout=120, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Ran 0 tests", result.stderr)
                self.assertEqual(list(live_state.iterdir()), [])
                self.assertEqual(list(live_workspace.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
