import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SPEC = importlib.util.spec_from_file_location("agent_notify_status", ROOT / "agent-notify/status.py")
STATUS = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(STATUS)


class _TTY:
    def isatty(self):
        return True


class _Reviews:
    def render(self):
        return ["review"] * STATUS.review_lines_free()


class MonitorFrameTests(unittest.TestCase):
    def test_frame_fits_24_line_terminal_with_unassigned_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks").mkdir()
            (root / "plans").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            for index in range(4):
                (root / f"tasks/task-{index}.json").write_text(json.dumps({
                    "task_id": f"task-{index}", "plan_id": "plan", "pipeline_managed": True,
                    "agent": None, "state": "idle", "task_status": "ready",
                }))
            previous = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
            os.environ["AGENT_WORKFLOW_STATE_ROOT"] = str(root)
            try:
                with patch.object(STATUS.sys, "stdout", _TTY()), \
                     patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, 24))), \
                     patch.object(STATUS, "agent_lines", return_value=["agent"]):
                    lines = STATUS.frame(_Reviews()).splitlines()
            finally:
                if previous is None:
                    os.environ.pop("AGENT_WORKFLOW_STATE_ROOT", None)
                else:
                    os.environ["AGENT_WORKFLOW_STATE_ROOT"] = previous
            self.assertLessEqual(len(lines), 24)

    def test_frame_fits_small_terminals_when_task_omission_row_is_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks").mkdir()
            (root / "plans").mkdir()
            (root / "plans/plan.json").write_text(json.dumps({"plan_id": "plan", "status": "approved"}))
            for index in range(5):
                (root / f"tasks/unassigned-{index}.json").write_text(json.dumps({
                    "task_id": f"unassigned-{index}", "plan_id": "plan", "pipeline_managed": True,
                    "agent": None, "state": "idle", "task_status": "ready",
                }))
            for index in range(10):
                (root / f"tasks/active-{index}.json").write_text(json.dumps({
                    "task_id": f"active-{index}", "plan_id": "plan", "pipeline_managed": True,
                    "agent": "codex", "phase": "coding", "state": "busy", "task_status": "in_progress",
                }))
            previous = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
            os.environ["AGENT_WORKFLOW_STATE_ROOT"] = str(root)
            try:
                for height in (16, 20, 24):
                    with self.subTest(height=height), \
                         patch.object(STATUS.sys, "stdout", _TTY()), \
                         patch.object(STATUS.os, "get_terminal_size", return_value=os.terminal_size((120, height))), \
                         patch.object(STATUS, "agent_lines", return_value=["agent"]):
                        lines = STATUS.frame(_Reviews()).splitlines()
                    self.assertLessEqual(len(lines), height)
                    self.assertNotIn("割当済みtaskなし", "\n".join(lines))
            finally:
                if previous is None:
                    os.environ.pop("AGENT_WORKFLOW_STATE_ROOT", None)
                else:
                    os.environ["AGENT_WORKFLOW_STATE_ROOT"] = previous


if __name__ == "__main__":
    unittest.main()
