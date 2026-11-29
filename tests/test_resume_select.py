import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.resume_select import select_candidate


class ResumeSelectTests(unittest.TestCase):
    def test_duplicate_cli_panes_receive_distinct_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "agents").mkdir()
            data = {"resume_candidates": [
                {"task_id": "task-a", "agent": "codex", "auto_resume": True, "prompt": "resume a"},
                {"task_id": "task-b", "agent": "codex", "auto_resume": True, "prompt": "resume b"},
            ]}
            first = select_candidate(data, {"codex"}, state, set())
            second = select_candidate(data, {"codex"}, state, {first["task_id"]})
            self.assertEqual({first["task_id"], second["task_id"]}, {"task-a", "task-b"})


if __name__ == "__main__":
    unittest.main()
