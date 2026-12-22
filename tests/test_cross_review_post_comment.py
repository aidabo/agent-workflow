import json
import hashlib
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
        body = json.loads(run.call_args.kwargs["input"])["body"]
        self.assertTrue(body.startswith("review body\n\n<!-- agent-workflow-cross-review:"))
        self.assertIn(hashlib.sha256(b"review body").hexdigest(), body)

    def test_retry_finds_existing_comment_and_does_not_post_duplicate(self):
        marker = hashlib.sha256(b"review body").hexdigest()
        pages = [[{"body": f"review body\n\n<!-- agent-workflow-cross-review:{marker} -->"}]]
        with patch("post_comment.run_gh", return_value=SimpleNamespace(
                returncode=0, stdout=json.dumps(pages), stderr="")) as run:
            post_comment("owner/repo", 12, "review body", retry=True)
        run.assert_called_once()
        self.assertIn("--paginate", run.call_args.args[0])

    def test_retry_posts_when_comment_is_absent(self):
        with patch("post_comment.run_gh", side_effect=[
                SimpleNamespace(returncode=0, stdout="[[]]", stderr=""),
                SimpleNamespace(returncode=0, stdout="{}", stderr=""),
        ]) as run:
            post_comment("owner/repo", 12, "review body", retry=True)
        self.assertEqual(run.call_count, 2)
        self.assertIn("-X", run.call_args.args[0])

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
