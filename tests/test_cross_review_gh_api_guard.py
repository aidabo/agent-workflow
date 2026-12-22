import json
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
from gh_api_guard import ApiLockTimeout, GitHubApiCooldown, run_gh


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
                with self.assertRaises(ApiLockTimeout) as raised:
                    run_gh(["gh", "api"], timeout=3)
            self.assertFalse((Path(tmp) / "gh-rate-limit.json").exists())
        self.assertEqual(raised.exception.timeout, 3)
        run.assert_not_called()

    def test_request_timeout_records_short_shared_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "gh-rate-limit.json"
            with (
                patch("gh_api_guard.state_dir", return_value=Path(tmp)),
                patch("gh_api_guard.time.time", return_value=100.0),
                patch("gh_api_guard.subprocess.run", side_effect=subprocess.TimeoutExpired(["gh", "api"], 12)),
                patch.dict("os.environ", {
                    "CR_GH_TIMEOUT_BACKOFF_SECONDS": "30",
                    "CR_GH_TIMEOUT_BACKOFF_MAX_SECONDS": "120",
                }),
            ):
                with self.assertRaises(subprocess.TimeoutExpired):
                    run_gh(["gh", "api"], timeout=12)

            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertEqual(saved["reason"], "request_timeout")
            self.assertEqual(saved["timeout_failures"], 1)
            self.assertEqual(saved["cooldown_seconds"], 30)

            with patch("gh_api_guard.state_dir", return_value=Path(tmp)), \
                    patch("gh_api_guard.time.time", return_value=110.0), \
                    patch("gh_api_guard.subprocess.run") as run:
                with self.assertRaisesRegex(GitHubApiCooldown, "request_timeout"):
                    run_gh(["gh", "api"], timeout=12)
            run.assert_not_called()

    def test_successful_request_clears_expired_timeout_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "gh-rate-limit.json"
            state.write_text(json.dumps({
                "reason": "request_timeout", "timeout_failures": 1,
                "retry_after": 90, "cooldown_seconds": 30,
            }), encoding="utf-8")
            completed = subprocess.CompletedProcess(["gh", "api"], 0, "[]", "")
            with patch("gh_api_guard.state_dir", return_value=Path(tmp)), \
                    patch("gh_api_guard.time.time", return_value=100.0), \
                    patch("gh_api_guard.subprocess.run", return_value=completed):
                self.assertEqual(run_gh(["gh", "api"], timeout=12).returncode, 0)
            self.assertFalse(state.exists())


if __name__ == "__main__":
    unittest.main()
