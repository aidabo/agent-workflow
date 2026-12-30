import time
import os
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
from gh_api_guard import ApiLockTimeout, GitHubApiCooldown, cooldown_reason, run_gh


class GitHubApiGuardTests(unittest.TestCase):
    def setUp(self):
        # 回数の試験では、使い切った時刻の照会（rate_limit_reset_at）を外す（S1 の試験は別のクラス）
        patcher = patch("gh_api_guard.rate_limit_reset_at", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cooldown_reason_handles_legacy_state_without_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "gh-rate-limit.json"
            state.write_text(json.dumps({"failures": 2, "retry_after": 200}), encoding="utf-8")
            with patch("gh_api_guard.state_dir", return_value=Path(tmp)):
                self.assertEqual(cooldown_reason(), "github_api")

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

    def test_explicit_lock_wait_does_not_change_request_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("gh_api_guard.state_dir", return_value=Path(tmp)),
                patch("gh_api_guard.fcntl.flock", side_effect=BlockingIOError),
                patch("gh_api_guard.time.monotonic", side_effect=[0.0, 1.1]),
                patch("gh_api_guard.time.sleep"),
                patch("gh_api_guard.subprocess.run") as run,
            ):
                with self.assertRaises(ApiLockTimeout) as raised:
                    run_gh(["gh", "api"], timeout=15, lock_wait=1)
            self.assertEqual(raised.exception.timeout, 1)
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

    def test_rate_limit_failure_count_survives_an_intervening_timeout(self):
        rate_limit = subprocess.CompletedProcess(["gh", "api"], 1, "", "API rate limit exceeded")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "gh-rate-limit.json"
            with patch("gh_api_guard.state_dir", return_value=Path(tmp)), \
                    patch.dict("os.environ", {
                        "CR_GH_RATE_LIMIT_BACKOFF_SECONDS": "60",
                        "CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS": "1800",
                        "CR_GH_TIMEOUT_BACKOFF_SECONDS": "30",
                        "CR_GH_TIMEOUT_BACKOFF_MAX_SECONDS": "300",
                    }), \
                    patch("gh_api_guard.subprocess.run", side_effect=[
                        rate_limit,
                        subprocess.TimeoutExpired(["gh", "api"], 12),
                        rate_limit,
                    ]):
                with patch("gh_api_guard.time.time", return_value=100.0):
                    run_gh(["gh", "api"], timeout=12)
                with patch("gh_api_guard.time.time", return_value=200.0):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        run_gh(["gh", "api"], timeout=12)
                timeout_state = json.loads(state.read_text(encoding="utf-8"))
                self.assertEqual(timeout_state["failures"], 1)
                self.assertEqual(timeout_state["timeout_failures"], 1)
                with patch("gh_api_guard.time.time", return_value=300.0):
                    run_gh(["gh", "api"], timeout=12)

            saved = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(saved["reason"], "rate_limit")
        self.assertEqual(saved["failures"], 2)
        self.assertEqual(saved["cooldown_seconds"], 120)

    def test_timeout_backoff_doubles_and_obeys_its_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "gh-rate-limit.json"
            with patch("gh_api_guard.state_dir", return_value=Path(tmp)), \
                    patch.dict("os.environ", {
                        "CR_GH_TIMEOUT_BACKOFF_SECONDS": "30",
                        "CR_GH_TIMEOUT_BACKOFF_MAX_SECONDS": "45",
                    }), \
                    patch("gh_api_guard.subprocess.run", side_effect=[
                        subprocess.TimeoutExpired(["gh", "api"], 12),
                        subprocess.TimeoutExpired(["gh", "api"], 12),
                    ]):
                for now in (100.0, 200.0):
                    with patch("gh_api_guard.time.time", return_value=now):
                        with self.assertRaises(subprocess.TimeoutExpired):
                            run_gh(["gh", "api"], timeout=12)
            saved = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(saved["timeout_failures"], 2)
        self.assertEqual(saved["cooldown_seconds"], 45)



class RateLimitResetTest(unittest.TestCase):
    """2026-12-30 S1: after a primary rate limit, wait until GitHub's reset time."""

    def _limited(self):
        return subprocess.CompletedProcess([], 1, stdout="", stderr="API rate limit exceeded for user")

    def test_rate_limit_waits_until_reset_time(self):
        import gh_api_guard
        with tempfile.TemporaryDirectory() as tmp, \
                patch("gh_api_guard.state_dir", return_value=Path(tmp)), \
                patch("gh_api_guard.subprocess.run", return_value=self._limited()), \
                patch("gh_api_guard.rate_limit_reset_at", return_value=time.time() + 1200):
            run_gh(["gh", "pr", "list"], capture_output=True, text=True, timeout=1)
            state = json.loads((Path(tmp) / "gh-rate-limit.json").read_text())
        self.assertGreaterEqual(state["cooldown_seconds"], 1200)
        self.assertLessEqual(state["cooldown_seconds"], 1210)
        self.assertEqual(state["reason"], "rate_limit")

    def test_reset_wait_is_capped(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"CR_GH_RATE_LIMIT_RESET_MAX_SECONDS": "600"}), \
                patch("gh_api_guard.state_dir", return_value=Path(tmp)), \
                patch("gh_api_guard.subprocess.run", return_value=self._limited()), \
                patch("gh_api_guard.rate_limit_reset_at", return_value=time.time() + 7200):
            run_gh(["gh", "pr", "list"], capture_output=True, text=True, timeout=1)
            state = json.loads((Path(tmp) / "gh-rate-limit.json").read_text())
        self.assertEqual(state["cooldown_seconds"], 600)

    def test_secondary_limit_without_reset_keeps_exponential_backoff(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch("gh_api_guard.state_dir", return_value=Path(tmp)), \
                patch("gh_api_guard.subprocess.run", return_value=self._limited()), \
                patch("gh_api_guard.rate_limit_reset_at", return_value=None):
            run_gh(["gh", "pr", "list"], capture_output=True, text=True, timeout=1)
            state = json.loads((Path(tmp) / "gh-rate-limit.json").read_text())
        self.assertEqual(state["cooldown_seconds"], 60)

    def test_reset_query_reads_only_exhausted_resources(self):
        import gh_api_guard
        with patch("gh_api_guard.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="1767060000\n", stderr="")) as run:
            self.assertEqual(gh_api_guard.rate_limit_reset_at(), 1767060000.0)
        query = run.call_args.args[0][-1]
        self.assertIn(".remaining == 0", query)
        self.assertIn("(.core, .graphql, .search)", query)
        self.assertNotIn(".resources[]", query)
        with patch("gh_api_guard.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
            self.assertIsNone(gh_api_guard.rate_limit_reset_at())

if __name__ == "__main__":
    unittest.main()
