import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.project_artifacts import discover_project_artifacts
from agent_workflow.orchestrator_queue import execute


class ProjectArtifactDiscoveryTests(unittest.TestCase):
    def test_discovers_plan_and_deduplicates_task_metadata_with_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "social"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({"workspace_root": "${WORKSPACE}", "projects": {
                "30-social-push-relay": {"repo": "aidabo/social-push-relay", "repo_dir": "${WORKSPACE}/social"},
            }}))
            (docs / "plan.md").write_text("```md\n# Example only\n```\n# Plan\n- plan: relay-plan-1 (approved)\n")
            (docs / "security.md").write_text(
                "# Security\n- Plan: `relay-plan-1`\n- Task: `sns-relay-phase0` (G0)\n")
            (docs / "provider.md").write_text(
                "# Providers\n- Plan: `relay-plan-1`\n- Task: `sns-relay-phase0` (G0)\n- Status: **ready**\n")
            (docs / "malformed.md").write_text("- Task: bad/id\n- Plan: bad#id\n")

            with patch.dict("os.environ", {"WORKSPACE": str(workspace)}):
                result = discover_project_artifacts(workspace)

        self.assertEqual(result["plans"][0]["plan_id"], "relay-plan-1")
        self.assertEqual(result["plans"][0]["status"], "approved")
        self.assertEqual(result["plans"][0]["title"], "Plan")
        self.assertEqual(len(result["tasks"]), 1)
        self.assertEqual(result["tasks"][0]["title"], "Providers")
        task = result["tasks"][0]
        self.assertEqual(task["task_id"], "sns-relay-phase0")
        self.assertEqual(task["plan_id"], "relay-plan-1")
        self.assertEqual(task["status"], "ready")
        self.assertEqual(len(task["source_paths"]), 2)
        self.assertTrue(task["modified_at"])
        self.assertEqual(result["warnings"], [])

    def test_skips_registered_project_outside_workspace(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as external:
            workspace = Path(tmp)
            (workspace / "agent-context.json").write_text(json.dumps({"workspace_root": str(workspace), "projects": {
                "external": {"repo_dir": external},
            }}))
            result = discover_project_artifacts(workspace)

        self.assertEqual(result["plans"], [])
        self.assertEqual(result["tasks"], [])
        self.assertTrue(any("outside workspace" in warning for warning in result["warnings"]))

    def test_status_and_tasks_expose_project_artifacts_without_importing_them_as_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "project"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            root = workspace / "state"
            root.mkdir()
            (workspace / "agent-context.json").write_text(json.dumps({"workspace_root": str(workspace), "projects": {
                "project": {"repo_dir": str(repo)},
            }}))
            (docs / "plan.md").write_text("- plan: plan-1 (approved)\n")
            (docs / "task.md").write_text("- Plan: plan-1\n- Task: task-1\n- Status: ready\n")
            command = {"workspace": str(workspace), "verb": "tasks", "params": {}}

            result = execute(root, command)
            filtered = execute(root, {**command, "params": {"state": "done"}})

            status = execute(root, {**command, "verb": "status"})

        self.assertEqual(result["project_tasks"][0]["task_id"], "task-1")
        self.assertEqual(filtered["project_tasks"][0]["task_id"], "task-1")
        self.assertEqual(filtered["project_tasks_filter"], "not_applied")
        self.assertEqual(filtered["project_artifacts_warnings"], [])
        self.assertEqual(status["project_artifacts"]["plans"][0]["plan_id"], "plan-1")
        self.assertFalse((root / "tasks" / "task-1.json").exists())

    def test_skips_symlink_and_oversized_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "project"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({"workspace_root": str(workspace), "projects": {
                "project": {"repo_dir": str(repo)},
            }}))
            target = repo / "target.md"
            target.write_text("- Task: linked-task\n")
            (docs / "linked.md").symlink_to(target)
            (docs / "large.md").write_text("x" * 1_000_001)

            result = discover_project_artifacts(workspace)

        self.assertEqual(result["tasks"], [])

    def test_discovers_verification_matrix_owner_tasks_as_untracked_design_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "social"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({"workspace_root": str(workspace), "projects": {
                "social": {"repo_dir": str(repo)},
            }}))
            (docs / "verification-matrix.md").write_text(
                "plan: relay-plan-1.\n"
                "| AC | owner task | gate |\n"
                "|---|---|---|\n"
                "| AC-01 | relay-phase0 | G0 |\n"
            )
            result = discover_project_artifacts(workspace)
        self.assertEqual(result["plans"][0]["plan_id"], "relay-plan-1")
        self.assertEqual(result["tasks"][0]["task_id"], "relay-phase0")
        self.assertFalse(result["tasks"][0]["tracking_complete"])
        self.assertTrue(result["warnings"])

    def test_missing_or_invalid_context_returns_empty_discovery_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            self.assertEqual(discover_project_artifacts(workspace)["warnings"], [])
            (workspace / "agent-context.json").write_text("{")

            result = discover_project_artifacts(workspace)

        self.assertEqual(result["tasks"], [])
        self.assertTrue(result["warnings"])

    def test_missing_source_after_discovery_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "project"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({"workspace_root": str(workspace), "projects": {
                "project": {"repo_dir": str(repo)},
            }}))
            (docs / "task.md").write_text("- Task: task-1\n")
            with patch("agent_workflow.project_artifacts._modified", return_value=None):
                result = discover_project_artifacts(workspace)

        self.assertEqual(result["tasks"], [])

    def test_missing_design_tracking_is_explicitly_paused(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = workspace / "social"
            docs = repo / "docs"
            docs.mkdir(parents=True)
            (workspace / "agent-context.json").write_text(json.dumps({"workspace_root": str(workspace), "projects": {
                "social": {"repo_dir": str(repo)},
            }}))
            (docs / "verification-matrix.md").write_text(
                "plan: relay-plan-1\n| AC | owner task | gate |\n|---|---|---|\n"
                "| AC-01 | relay-phase0 | G0 |\n"
            )
            task = discover_project_artifacts(workspace)["tasks"][0]
        self.assertFalse(task["tracking_complete"])
        self.assertEqual(task["lifecycle_status"], "paused")
        self.assertIn("lifecycle_status", task["next_action"])


if __name__ == "__main__":
    unittest.main()
