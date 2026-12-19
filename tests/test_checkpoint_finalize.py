import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.status import main


class CheckpointFinalizeTests(unittest.TestCase):
    def test_advance_finalizes_checkpoint_when_pr_is_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                    "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                    "--state", "waiting_user", "--task-status", "ready_for_review",
                ]), 0)
            checkpoint_path = Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json"
            before = json.loads(checkpoint_path.read_text())
            self.assertEqual(before["state"], "waiting_user")

            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-30T05:16:41Z",
                "mergeCommit": {"oid": "abc123"},
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)

            checkpoint = json.loads(checkpoint_path.read_text())
            self.assertEqual((checkpoint["phase"], checkpoint["state"], checkpoint["task_status"]),
                             ("done", "done", "done"))
            self.assertEqual(checkpoint["merge_commit"], "abc123")
            self.assertEqual(checkpoint["merged_at"], "2026-11-30T05:16:41Z")
            self.assertEqual(checkpoint["next_action"], "task completed after PR merge")
            self.assertIn("does not need to be resumed", checkpoint["resume_note"])
            self.assertEqual(json.loads(output.getvalue())["warnings"], [])

    def test_advance_keeps_merged_task_done_when_final_checkpoint_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                    "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                    "--state", "waiting_user", "--task-status", "ready_for_review",
                ]), 0)
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-30T05:16:41Z",
                "mergeCommit": {"oid": "abc123"},
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), \
                    patch("agent_workflow.status.save_checkpoint", side_effect=OSError("disk full")), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)

            task = json.loads((Path(tmp) / ".agent-workflow/state/tasks/task-1.json").read_text())
            self.assertEqual((task["state"], task["task_status"]), ("done", "done"))
            self.assertIn("final checkpoint failed: disk full", json.loads(output.getvalue())["warnings"][0])

    def test_advance_reports_missing_agent_without_reverting_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    "begin", "--workspace", tmp, "--agent", "codex", "--task-id", "task-1",
                    "--repo", "owner/repo", "--pr", "42", "--phase", "code_human_review",
                    "--state", "waiting_user", "--task-status", "ready_for_review",
                ]), 0)
            task_path = Path(tmp) / ".agent-workflow/state/tasks/task-1.json"
            task = json.loads(task_path.read_text())
            task["agent"] = None
            task_path.write_text(json.dumps(task))
            response = SimpleNamespace(returncode=0, stdout=json.dumps({
                "state": "MERGED", "mergedAt": "2026-11-30T05:16:41Z",
                "mergeCommit": {"oid": "abc123"},
            }), stderr="")
            output = io.StringIO()
            with patch("agent_workflow.status.subprocess.run", return_value=response), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(main(["advance", "--workspace", tmp]), 0)

            task = json.loads(task_path.read_text())
            self.assertEqual((task["state"], task["task_status"]), ("done", "done"))
            self.assertIn("final checkpoint skipped: task has no assigned agent",
                          json.loads(output.getvalue())["warnings"][0])
            checkpoint_path = Path(tmp) / ".agent-workflow/state/checkpoints/task-1.json"
            self.assertEqual(json.loads(checkpoint_path.read_text())["state"], "waiting_user")


if __name__ == "__main__":
    unittest.main()
