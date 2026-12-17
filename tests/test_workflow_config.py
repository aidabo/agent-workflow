import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.workflow_config import (
    auto_advance_enabled,
    auto_continue_after_merge_enabled,
    load_workflow_config,
    load_workspace_workflow_config,
)


class WorkflowConfigTests(unittest.TestCase):
    def test_workspace_config_honors_agent_workflow_config_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            (workspace / "workflow.yaml").write_text("auto_plan_to_assign: false\n")
            override = Path(tmp) / "alternate-workflow.yaml"
            override.write_text("auto_plan_to_assign: true\nmax_plan_review_rounds: 4\n")
            with patch.dict(os.environ, {"AGENT_WORKFLOW_CONFIG": str(override)}):
                resolved = load_workspace_workflow_config(workspace)
                self.assertTrue(resolved["auto_plan_to_assign"])
                self.assertEqual(resolved["max_plan_review_rounds"], 4)

    def test_config_cli_reports_invalid_workflow_file_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "workflow.yaml").write_text("unknown_setting: true\n", encoding="utf-8")
            result = subprocess.run(
                [str(ROOT / "bin/agent-workflow-config"), "--workspace", str(workspace)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 78)
            self.assertIn("unknown workflow config key", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_existing_auto_flags_keep_legacy_scalar_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            path.write_text("auto_advance: 1\nauto_assign: yes\n", encoding="utf-8")
            config = load_workflow_config(path)
            self.assertEqual(config["auto_advance"], 1)
            self.assertEqual(config["auto_assign"], "yes")

    def test_loads_review_continuation_and_session_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            path.write_text(
                "worker_session: ThinkAI-Agents\n"
                "monitor_session: monitor\n"
                "orchestrator_session: orchestrator\n"
                "review_followup_mode: all\n"
                "continue_after_review: true\n"
                "assignment_send_delay: 0.5\n"
            )
            config = load_workflow_config(path)
            self.assertEqual(config["review_followup_mode"], "all")
            self.assertTrue(config["continue_after_review"])
            self.assertEqual(config["monitor_session"], "monitor")

    def test_auto_continue_after_merge_inherits_or_overrides_auto_advance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            path.write_text("auto_advance: false\nauto_continue_after_merge: null\n", encoding="utf-8")
            config = load_workflow_config(path)
            self.assertFalse(auto_continue_after_merge_enabled(config))

            path.write_text("auto_advance: false\nauto_continue_after_merge: true\n", encoding="utf-8")
            config = load_workflow_config(path)
            self.assertTrue(auto_continue_after_merge_enabled(config))
            rendered = subprocess.run(
                [str(ROOT / "bin/agent-workflow-config"), "--workspace", tmp],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            self.assertTrue(json.loads(rendered.stdout)["auto_continue_after_merge_enabled"])

            path.write_text("auto_advance: true\nauto_continue_after_merge: false\n", encoding="utf-8")
            self.assertFalse(auto_continue_after_merge_enabled(load_workflow_config(path)))

    def test_explicit_monitor_environment_overrides_workflow_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            path.write_text("auto_advance: true\nauto_continue_after_merge: false\n", encoding="utf-8")
            config = load_workflow_config(path)
            self.assertTrue(auto_advance_enabled(config, "1"))
            self.assertTrue(auto_continue_after_merge_enabled(config, "1", "0"))
            path.write_text("auto_advance: false\nauto_continue_after_merge: null\n", encoding="utf-8")
            config = load_workflow_config(path)
            self.assertTrue(auto_continue_after_merge_enabled(config, None, "1"))

    def test_autonomous_pipeline_settings_default_safe_and_resolve_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            defaults = load_workflow_config(path)
            self.assertFalse(defaults["auto_plan_to_assign"])
            self.assertEqual(defaults["max_plan_review_rounds"], 3)
            self.assertIsNone(defaults["auto_continue_after_merge"])

            path.write_text(
                "auto_plan_to_assign: true\n"
                "max_plan_review_rounds: 2\n"
                "auto_continue_after_merge: true\n"
            )
            config = load_workflow_config(path)
            self.assertTrue(config["auto_plan_to_assign"])
            self.assertEqual(config["max_plan_review_rounds"], 2)
            self.assertTrue(config["auto_continue_after_merge"])
            rendered = subprocess.run(
                [str(ROOT / "bin/agent-workflow"), "config", "--workspace", tmp, "--config", str(path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            output = json.loads(rendered.stdout)["config"]
            self.assertTrue(output["auto_plan_to_assign"])
            self.assertEqual(output["max_plan_review_rounds"], 2)
            self.assertTrue(output["auto_continue_after_merge"])

            path.write_text("max_plan_review_rounds: 0\n")
            with self.assertRaises(ValueError):
                load_workflow_config(path)

    def test_rejects_unknown_or_nested_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            path.write_text("unknown: true\n")
            with self.assertRaises(ValueError):
                load_workflow_config(path)

    def test_preserves_hash_inside_quotes_and_rejects_negative_delay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            path.write_text('worker_session: "my #box" # comment\n')
            self.assertEqual(load_workflow_config(path)["worker_session"], "my #box")
            path.write_text("worker_session: bob's box # comment\n")
            self.assertEqual(load_workflow_config(path)["worker_session"], "bob's box")
            path.write_text("assignment_send_delay: -1\n")
            with self.assertRaises(ValueError):
                load_workflow_config(path)
            path.write_text("sessions:\n  monitor: value\n")
            with self.assertRaises(ValueError):
                load_workflow_config(path)


if __name__ == "__main__":
    unittest.main()
