import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cross-review"))

import _live_env_guard  # noqa: E402,F401
from post_comment import post_comment


class PostCommentTests(unittest.TestCase):
    def test_posts_report_body_through_rest_issue_comments(self):
        with patch("post_comment.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as run:
            post_comment("owner/repo", 12, "review body")
        self.assertEqual(run.call_args.args[0], [
            "gh", "api", "-X", "POST", "repos/owner/repo/issues/12/comments", "--input", "-",
        ])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"body": "review body"})


if __name__ == "__main__":
    unittest.main()
