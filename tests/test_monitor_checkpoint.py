import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow.monitor_data import format_task_lines


class MonitorCheckpointTests(unittest.TestCase):
    def test_checkpoint_size_is_shown_and_large_checkpoint_is_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "checkpoints").mkdir()
            (root / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "agent": "codex", "phase": "coding",
                "state": "busy", "heartbeat_at": "now",
            }))
            (root / "checkpoints/task-1.json").write_text("x" * (512 * 1024 + 1))
            lines = format_task_lines(root)
            self.assertIn("checkpoint=large!", lines[0])

    def test_large_checkpoint_warning_precedes_optional_detail_in_compact_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "checkpoints").mkdir()
            (root / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "agent": "codex", "phase": "coding", "state": "busy",
                "goal": "a long explanation that may be truncated", "next_action": "run tests",
            }))
            (root / "checkpoints/task-1.json").write_text("x" * (512 * 1024 + 1))
            with patch("agent_workflow.monitor_data.shutil.get_terminal_size", return_value=os.terminal_size((80, 24))):
                line = format_task_lines(root)[0]
            self.assertIn("checkpoint=large!", line)
            self.assertLess(line.index("checkpoint=large!"), line.index("内容="))

    def test_large_checkpoint_warning_survives_wide_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            (root / "tasks").mkdir(parents=True)
            (root / "checkpoints").mkdir()
            (root / "tasks/task-1.json").write_text(json.dumps({
                "task_id": "task-1", "agent": "codex", "phase": "coding", "state": "busy",
                "next_action": "a very long next action", "pr": 73,
                "review": {"status": "changes_requested"},
            }))
            (root / "checkpoints/task-1.json").write_text("x" * (512 * 1024 + 1))
            for width in (100, 150):
                with self.subTest(width=width), patch("agent_workflow.monitor_data.shutil.get_terminal_size",
                                                      return_value=os.terminal_size((width, 24))):
                    line = format_task_lines(root)[0]
                self.assertIn("checkpoint=large!", line)
                self.assertIn("次=a very", line)


if __name__ == "__main__":
    unittest.main()
