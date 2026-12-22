import json
import io
import sys
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from contextlib import redirect_stderr
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cross-review"))

import _live_env_guard  # noqa: E402,F401
from post_comment import main, post_comment


class PostCommentTests(unittest.TestCase):
    def test_posts_report_body_through_rest_issue_comments(self):
        with patch("post_comment.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as run:
            post_comment("owner/repo", 12, "review body")
        self.assertEqual(run.call_args.args[0], [
            "gh", "api", "-X", "POST", "repos/owner/repo/issues/12/comments", "--input", "-",
        ])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"body": "review body"})

    def test_cli_accepts_numeric_pr_number_and_markdown_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            markdown = Path(tmp) / "report.md"
            markdown.write_text("review body", encoding="utf-8")
            with patch.object(sys, "argv", ["post_comment.py", "owner/repo", "12", str(markdown)]), \
                    patch("post_comment.post_comment") as post:
                self.assertEqual(main(), 0)
        post.assert_called_once_with("owner/repo", 12, "review body")

    def test_cli_rejects_non_numeric_pr_number(self):
        stderr = io.StringIO()
        with patch.object(sys, "argv", ["post_comment.py", "owner/repo", "pr12", "report.md"]), \
                redirect_stderr(stderr):
            self.assertEqual(main(), 2)
        self.assertIn("usage: post_comment.py", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
