import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow import workspace_init  # noqa: E402


class WorkspaceInitTest(unittest.TestCase):
    def test_adds_github_repos_and_writes_agents_yaml_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            for name in ("app", "local"):
                subprocess.run(["git", "init", "-q", str(ws / name)], check=True)
            subprocess.run(["git", "-C", str(ws / "app"), "remote", "add", "origin", "git@github.com:acme/app.git"], check=True)
            config = Path(tmp) / "config.local.sh"
            env = {"CROSS_REVIEW_CONFIG": str(config)}
            with patch.dict(os.environ, env), patch.object(workspace_init, "installed_providers", return_value=["codex"]):
                self.assertEqual(workspace_init.main(["--workspace", str(ws), "--yes"]), 0)
                text = config.read_text()
                self.assertIn('"app|acme/app|', text)
                self.assertNotIn("me/my-backend", text)          # the example's template lines are dropped
                self.assertNotIn("local|", text)                 # no GitHub origin: not a review target
                self.assertIn("cli: codex", (ws / "agents.yaml").read_text())
                (ws / "agents.yaml").write_text("agents: []\n")
                self.assertEqual(workspace_init.main(["--workspace", str(ws), "--yes"]), 0)
                self.assertEqual(config.read_text(), text)       # nothing new: unchanged
                self.assertEqual((ws / "agents.yaml").read_text(), "agents: []\n")   # never overwritten

    def test_unsafe_names_and_lookalike_hosts_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            for name, url in (("bad$(x)", "git@github.com:acme/bad.git"), ("fake", "https://notgithub.com/acme/fake")):
                subprocess.run(["git", "init", "-q", str(ws / name)], check=True)
                subprocess.run(["git", "-C", str(ws / name), "remote", "add", "origin", url], check=True)
            self.assertEqual(workspace_init.workspace_repos(ws), [])
            config = Path(tmp) / "config.local.sh"
            with patch.dict(os.environ, {"CROSS_REVIEW_CONFIG": str(config)}), \
                    patch.object(workspace_init, "installed_providers", return_value=[]):
                workspace_init.main(["--workspace", str(ws), "--yes"])
            self.assertFalse(config.exists())                  # nothing to review: no empty REPOS=()


if __name__ == "__main__":
    unittest.main()
