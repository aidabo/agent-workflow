import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cross-review"))

import _live_env_guard  # noqa: E402,F401
from gh_api_guard import run_gh


class GitHubApiGuardTests(unittest.TestCase):
    def test_waits_for_lock_up_to_request_timeout(self):
        completed = subprocess.CompletedProcess(["gh", "api"], 0, "[]", "")
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("gh_api_guard.state_dir", return_value=Path(tmp)),
                patch("gh_api_guard.fcntl.flock", side_effect=[BlockingIOError, None]) as flock,
                patch("gh_api_guard.time.monotonic", side_effect=[0.0, 2.1]),
                patch("gh_api_guard.time.sleep"),
                patch("gh_api_guard.subprocess.run", return_value=completed),
            ):
                self.assertEqual(run_gh(["gh", "api"], timeout=3).returncode, 0)
            self.assertEqual(flock.call_count, 2)

    def test_raises_timeout_when_lock_wait_expires(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("gh_api_guard.state_dir", return_value=Path(tmp)),
                patch("gh_api_guard.fcntl.flock", side_effect=BlockingIOError),
                patch("gh_api_guard.time.monotonic", side_effect=[0.0, 3.1]),
                patch("gh_api_guard.time.sleep"),
                patch("gh_api_guard.subprocess.run") as run,
            ):
                with self.assertRaises(subprocess.TimeoutExpired) as raised:
                    run_gh(["gh", "api"], timeout=3)
        self.assertEqual(raised.exception.timeout, 3)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
