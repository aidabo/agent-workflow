import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.workflow_config import load_workflow_config, load_workspace_workflow_config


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

    def test_autonomous_pipeline_settings_default_safe_and_resolve_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            defaults = load_workflow_config(path)
            self.assertFalse(defaults["auto_plan_to_assign"])
            self.assertEqual(defaults["max_plan_review_rounds"], 3)
            self.assertIsNone(defaults["auto_continue_after_merge"])
            self.assertTrue(defaults["continue_after_review"])
            self.assertEqual(defaults["review_followup_mode"], "blocking")
            self.assertEqual(defaults["max_merge_waiting_prs"], 30)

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
            path.write_text("max_merge_waiting_prs: 31\n")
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


class ConfigGetCliTest(unittest.TestCase):
    def test_get_prints_one_value_for_shell_scripts(self):
        import subprocess
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "workflow.yaml").write_text("worker_session: my-agents\n")
            run = lambda key: subprocess.run([str(root / "bin/agent-workflow-config"), "--workspace", tmp, "--get", key],
                                             capture_output=True, text=True, check=False)
            self.assertEqual(run("worker_session").stdout.strip(), "my-agents")
            self.assertEqual(run("monitor_session").stdout.strip(), "agent-workflow-monitor")   # default
            self.assertNotEqual(run("no_such_key").returncode, 0)


if __name__ == "__main__":
    unittest.main()
