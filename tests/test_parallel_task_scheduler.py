import json
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.status import main


class ParallelTaskSchedulerTests(unittest.TestCase):
    def test_assign_ready_assigns_independent_tasks_in_parallel(self):
        with tempfile.TemporaryDirectory() as tmp:
            for task_id, dependencies in (("task-a", []), ("task-b", []), ("task-c", ["task-a"])):
                self.assertEqual(main([
                    "plan-create", "--workspace", tmp, "--plan-id", "plan-1", "--title", "Plan", "--requirement", "R",
                ]), 0) if task_id == "task-a" else None
                args = [
                    "task-create", "--workspace", tmp, "--task-id", task_id, "--plan-id", "plan-1",
                    "--summary", task_id, "--goal", "goal",
                ]
                for dependency in dependencies:
                    args.extend(["--depends-on", dependency])
                self.assertEqual(main(args), 0)
            self.assertEqual(main(["plan-approve", "--workspace", tmp, "--plan-id", "plan-1"]), 0)
            self.assertEqual(main([
                "assign-ready", "--workspace", tmp, "--plan-id", "plan-1", "--agent", "codex", "--agent", "claude",
            ]), 0)
            root = Path(tmp) / ".agent-workflow/state/tasks"
            task_a = json.loads((root / "task-a.json").read_text())
            task_b = json.loads((root / "task-b.json").read_text())
            task_c = json.loads((root / "task-c.json").read_text())
            self.assertEqual({task_a["agent"], task_b["agent"]}, {"codex", "claude"})
            self.assertIsNone(task_c["agent"])
            self.assertEqual(task_c["task_status"], "ready")
