import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.workflow_config import load_workflow_config


class WorkflowConfigTests(unittest.TestCase):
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
