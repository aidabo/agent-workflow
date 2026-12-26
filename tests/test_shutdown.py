import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]


class ShutdownTests(unittest.TestCase):
    def test_terminate_checkpoints_fenced_and_legacy_tasks_without_live_tmux(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            state = workspace / "state"
            (state / "tasks").mkdir(parents=True)
            (state / "tasks/current.json").write_text(json.dumps({
                "task_id": "current", "agent": "codex", "assignment_contract": 2,
                "assignment_id": "current-id", "phase": "coding", "state": "busy",
                "task_status": "in_progress", "next_action": "continue current",
            }))
            (state / "tasks/legacy.json").write_text(json.dumps({
                "task_id": "legacy", "agent": "claude", "phase": "coding", "state": "busy",
                "task_status": "in_progress", "next_action": "continue legacy",
            }))
            fake_bin = workspace / "bin"
            fake_bin.mkdir()
            fake_tmux = fake_bin / "tmux"
            fake_tmux.write_text("#!/bin/sh\nexit 1\n")
            fake_tmux.chmod(0o755)
            env = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"}
            result = subprocess.run([
                str(ROOT / "bin/agent-workflow-shutdown"), "--terminate",
                "--workspace", tmp, "--state-root", str(state),
            ], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("checkpointed tasks: 2", result.stdout)
            for task_id, next_action in (("current", "continue current"), ("legacy", "continue legacy")):
                checkpoint = json.loads((state / f"checkpoints/{task_id}.json").read_text())
                self.assertEqual(checkpoint["next_action"], next_action)
