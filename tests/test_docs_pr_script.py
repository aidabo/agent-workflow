import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/agent-workflow-docs-pr"


class DocsPrScriptTests(unittest.TestCase):
    def git(self, cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_dry_run_validates_without_creating_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "product"
            target.mkdir(parents=True)
            (workspace / ".agent-workflow/state").mkdir(parents=True)
            self.git(target, "init", "-q")
            self.git(target, "config", "user.email", "test@example.invalid")
            self.git(target, "config", "user.name", "Test")
            (target / "README.md").write_text("test\n", encoding="utf-8")
            self.git(target, "add", "README.md")
            self.git(target, "commit", "-qm", "init")
            self.git(target, "update-ref", "refs/remotes/origin/main", "HEAD")
            result = subprocess.run(
                [str(SCRIPT), "--workspace", str(workspace), "--target-repo", str(target), "--plan-id", "plan-1", "--dry-run"],
                env={**os.environ, "CROSS_REVIEW_AGENT": "codex"},
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("branch=docs/workflow-plan-1", result.stdout)
            self.assertFalse((workspace / "product-workflow-plan-1").exists())

    def test_workspace_itself_is_rejected_before_worktree_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / ".agent-workflow/state").mkdir(parents=True)
            self.git(workspace, "init", "-q")
            self.git(workspace, "config", "user.email", "test@example.invalid")
            self.git(workspace, "config", "user.name", "Test")
            (workspace / "README.md").write_text("test\n", encoding="utf-8")
            self.git(workspace, "add", "README.md")
            self.git(workspace, "commit", "-qm", "init")
            self.git(workspace, "update-ref", "refs/remotes/origin/main", "HEAD")
            result = subprocess.run(
                [str(SCRIPT), "--workspace", str(workspace), "--target-repo", str(workspace), "--plan-id", "plan-1", "--dry-run"],
                env={**os.environ, "CROSS_REVIEW_AGENT": "codex"},
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 64)
            self.assertIn("must not be the workflow workspace", result.stderr)
