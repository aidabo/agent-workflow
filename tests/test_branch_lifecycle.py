import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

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

    def test_superseded_task_follows_completed_revision_for_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            (state / "tasks").mkdir(parents=True)
            context = {"purpose_key": "purpose", "repo_dir": str(root / "missing"), "branch": "feat/purpose"}
            (state / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "state": "waiting_user", "task_status": "ready_for_review",
                "superseded_by": "task-1-r1", **context,
            }))
            (state / "tasks/task-1-r1.json").write_text(json.dumps({
                "task_id": "task-1-r1", "state": "done", "task_status": "done",
                "previous_task_id": "task-1", **context,
            }))
            result = inspect_groups(state)[0]
            self.assertNotEqual(result.get("reason"), "active tasks remain")

    def test_active_task_in_other_purpose_blocks_same_worktree_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            (state / "tasks").mkdir(parents=True)
            context = {"repo_dir": str(root / "repo-purpose"), "branch": "feat/shared"}
            (state / "tasks/done.json").write_text(json.dumps({
                "task_id": "done", "purpose_key": "old-purpose", "state": "done", "task_status": "done", **context,
            }))
            (state / "tasks/active.json").write_text(json.dumps({
                "task_id": "active", "purpose_key": "new-purpose", "state": "busy", "task_status": "in_progress", **context,
            }))
            old_group = next(item for item in inspect_groups(state) if item["purpose_key"] == "old-purpose")
            self.assertEqual(old_group["reason"], "worktree is used by active tasks")
            self.assertEqual(old_group["active_task_ids"], ["active"])


if __name__ == "__main__":
    unittest.main()
