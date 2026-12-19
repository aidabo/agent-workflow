import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR = ROOT / "agent-notify" / "monitor-supervisor.sh"


class MonitorSupervisorTests(unittest.TestCase):
    def test_success_exits_without_restart(self):
        result = subprocess.run(["bash", str(SUPERVISOR), "true"], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")

    def test_failure_restarts_then_success_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "attempt"
            child = Path(tmp) / "child.sh"
            child.write_text('#!/usr/bin/env bash\nif [[ -f "$1" ]]; then exit 0; fi\ntouch "$1"\nexit 7\n')
            result = subprocess.run(["bash", str(SUPERVISOR), "bash", str(child), str(marker)],
                                    capture_output=True, text=True, timeout=8)
            self.assertEqual(result.returncode, 0)
            self.assertTrue(marker.exists())
            self.assertIn("process exited (7); restarting", result.stderr)
