import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.branch_lifecycle import apply_candidates, inspect_groups


def git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


class BranchLifecycleTests(unittest.TestCase):
    def test_completed_clean_merged_worktree_is_candidate_and_can_be_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            worktree = root / "repo-purpose"
            repo.mkdir()
            git(repo, "init", "-b", "main")
            git(repo, "config", "user.email", "test@example.invalid")
            git(repo, "config", "user.name", "Test")
            (repo / "README.md").write_text("base\n")
            git(repo, "add", "README.md")
            git(repo, "commit", "-m", "base")
            git(repo, "worktree", "add", "-b", "feat/purpose", str(worktree))
            (worktree / "feature.txt").write_text("done\n")
            git(worktree, "add", "feature.txt")
            git(worktree, "commit", "-m", "feature")
            git(repo, "merge", "--no-ff", "feat/purpose", "-m", "merge")

            state = root / "state"
            (state / "tasks").mkdir(parents=True)
            (state / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "purpose_key": "purpose", "state": "done",
                "task_status": "done", "repo_dir": str(worktree), "branch": "feat/purpose",
            }))
            candidates = inspect_groups(state)
            self.assertEqual(candidates[0]["status"], "candidate")
            self.assertEqual(apply_candidates(candidates)[0]["branch"], "feat/purpose")
            self.assertFalse(worktree.exists())
            self.assertNotIn("feat/purpose", git(repo, "branch", "--format=%(refname:short)"))


if __name__ == "__main__":
    unittest.main()
