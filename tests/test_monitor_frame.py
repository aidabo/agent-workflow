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


if __name__ == "__main__":
    unittest.main()
