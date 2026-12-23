import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_workflow.project_artifacts import discover_project_artifacts
from agent_workflow.task_lifecycle import lifecycle_error, tracking_missing


class TaskLifecycleTests(unittest.TestCase):
    def test_design_task_requires_explicit_lifecycle_and_next_action(self):
        self.assertIsNone(lifecycle_error({
            "task_id": "review-next-1", "phase": "docs", "pipeline_managed": True,
        }))
        self.assertTrue(tracking_missing({"task_id": "legacy", "phase": "docs"}))
        self.assertIsNotNone(lifecycle_error({
            "task_id": "design-1", "phase": "docs", "pipeline_managed": True,
        }))
        self.assertIsNone(lifecycle_error({
            "task_id": "design-1", "phase": "docs", "pipeline_managed": True,
            "lifecycle_status": "paused", "next_action": "provider decision",
        }))

    def test_project_artifact_exposes_tracking_completeness(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "social"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({
                "workspace_root": str(workspace),
                "projects": {"social": {"repo_dir": str(repo)}},
            }))
            (docs / "plan.md").write_text("- plan: relay-1 (approved)\n")
            (docs / "task.md").write_text(
                "- Plan: relay-1\n- Task: relay-phase0\n"
                "- Lifecycle: paused\n- Next action: restore provider decision record\n"
            )
            result = discover_project_artifacts(workspace)
        self.assertTrue(result["tasks"][0]["tracking_complete"])
        self.assertEqual(result["tasks"][0]["lifecycle_status"], "paused")
        self.assertEqual(result["tasks"][0]["next_action"], "restore provider decision record")


if __name__ == "__main__":
    unittest.main()
