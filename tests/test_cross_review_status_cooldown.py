import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cross-review"))

import _live_env_guard  # noqa: E402,F401
import status  # noqa: E402


class CrossReviewCooldownStatusTests(unittest.TestCase):
    def test_active_cooldown_uses_cache_and_shows_retry_countdown_without_api_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            cache = [{
                "number": 1420,
                "state": "OPEN",
                "headRefOid": "0123456789abcdef",
                "labels": [],
                "author": {"login": "aidabo"},
                "title": "Cached PR",
                "baseRefName": "main",
            }]
            status.save_pr_cache(str(state), "demo", "aidabo/demo", cache)
            env = {
                "CR_REPOS": f"demo|aidabo/demo|{tmp}|{tmp}/reports|",
                "CR_STATE_DIR": str(state),
                "CR_INBOX_DIR": str(Path(tmp) / "inbox"),
                "CR_TRUSTED": "aidabo",
                "NO_COLOR": "1",
            }
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(status, "cooldown_remaining", return_value=125), \
                    patch.object(status, "cooldown_reason", return_value="request_timeout"), \
                    patch.object(status, "list_pull_requests") as list_prs, \
                    redirect_stdout(output):
                self.assertEqual(status.main(), 0)

        list_prs.assert_not_called()
        self.assertIn("GitHub cooldown (request timeout): polling paused · auto retry in 2:05 · cache oldest 0分前", output.getvalue())
        self.assertIn("#1420", output.getvalue())

    def test_active_cooldown_without_cache_is_reported_without_api_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "CR_REPOS": f"demo|aidabo/demo|{tmp}|{tmp}/reports|",
                "CR_STATE_DIR": str(Path(tmp) / "state"),
                "CR_INBOX_DIR": str(Path(tmp) / "inbox"),
                "CR_TRUSTED": "aidabo",
                "NO_COLOR": "1",
            }
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(status, "cooldown_remaining", return_value=75), \
                    patch.object(status, "cooldown_reason", return_value="request_timeout"), \
                    patch.object(status, "list_pull_requests") as list_prs, \
                    redirect_stdout(output):
                self.assertEqual(status.main(), 0)

        list_prs.assert_not_called()
        self.assertIn("No cached PR data: demo", output.getvalue())


if __name__ == "__main__":
    unittest.main()
