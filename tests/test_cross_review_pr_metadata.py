import json
import io
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cross-review"))

import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first
import pr_metadata
from pr_metadata import first_commit_oid, list_pull_requests, pull_request_metadata, pull_requests_for_head


class CrossReviewPrMetadataTests(unittest.TestCase):
    def test_cooldown_reason_cli_prints_current_reason(self):
        output = io.StringIO()
        with patch.object(pr_metadata.sys, "argv", ["pr_metadata.py", "--cooldown-reason"]), \
                patch("pr_metadata.cooldown_reason", return_value="request_timeout"), \
                redirect_stdout(output):
            self.assertEqual(pr_metadata.main(), 0)
        self.assertEqual(output.getvalue().strip(), "request_timeout")

    def test_reads_and_normalizes_pull_request_using_one_rest_request(self):
        calls = []
        response = {
                "number": 199,
                "title": "Plan",
                "state": "open",
                "draft": False,
                "commits": 3,
                "head": {"sha": "head-sha", "ref": "docs/plan", "repo": {"full_name": "owner/repo"}},
                "base": {"ref": "main", "repo": {"full_name": "owner/repo"}},
                "body": "body",
                "labels": [{"name": "author:codex"}],
                "user": {"login": "owner"},
                "html_url": "https://github.com/owner/repo/pull/199",
            }

        def run(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(stdout=json.dumps(response), stderr="", returncode=0)

        with patch("pr_metadata.subprocess.run", side_effect=run):
            result = pull_request_metadata("owner/repo", 199)

        self.assertEqual(calls, [["gh", "api", "repos/owner/repo/pulls/199"]])
        self.assertEqual(result["state"], "OPEN")
        self.assertEqual(result["headRefOid"], "head-sha")
        self.assertEqual(result["baseRefName"], "main")
        self.assertEqual(result["commitCount"], 3)
        self.assertEqual(result["url"], "https://github.com/owner/repo/pull/199")
        self.assertFalse(result["isCrossRepository"])

    def test_missing_head_repo_fails_closed_as_cross_repository(self):
        def run(_command, **_kwargs):
            return SimpleNamespace(stdout=json.dumps({
                "number": 1, "head": {"repo": None}, "base": {"repo": {"full_name": "owner/repo"}},
            }), stderr="", returncode=0)

        with patch("pr_metadata.subprocess.run", side_effect=run):
            result = pull_request_metadata("owner/repo", 1)

        self.assertTrue(result["isCrossRepository"])

    def test_lists_all_rest_pages_and_normalizes_pull_requests(self):
        pages = [[{"number": n, "state": "open", "head": {}, "base": {}} for n in range(1, 101)],
                 [{"number": 2, "state": "closed", "merged_at": "2026-01-01T00:00:00Z", "head": {}, "base": {}}]]
        responses = [SimpleNamespace(stdout=json.dumps(page), stderr="", returncode=0) for page in pages]
        with patch("pr_metadata.subprocess.run", side_effect=responses) as run:
            prs = list_pull_requests("owner/repo", "all")
        self.assertEqual([pr["number"] for pr in prs[:2]], [1, 2])
        self.assertEqual(prs[-1]["state"], "MERGED")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands, [
            ["gh", "api", "repos/owner/repo/pulls?state=all&per_page=100&page=1"],
            ["gh", "api", "repos/owner/repo/pulls?state=all&per_page=100&page=2"],
        ])

    def test_limit_requests_single_bounded_page(self):
        response = [{"number": n, "state": "open", "head": {}, "base": {}} for n in range(1, 41)]
        with patch("pr_metadata.subprocess.run", return_value=SimpleNamespace(
                stdout=json.dumps(response), stderr="", returncode=0)) as run:
            prs = list_pull_requests("owner/repo", "open", limit=40)
        self.assertEqual(len(prs), 40)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(
            run.call_args.args[0],
            ["gh", "api", "repos/owner/repo/pulls?state=open&per_page=40&page=1"],
        )

    def test_finds_pull_request_by_head_branch_using_rest(self):
        response = [{"number": 9, "state": "open", "head": {"ref": "docs/plan", "repo": {"full_name": "owner/repo"}},
                     "base": {"ref": "main", "repo": {"full_name": "owner/repo"}}}]
        with patch("pr_metadata.subprocess.run", return_value=SimpleNamespace(
                stdout=json.dumps(response), stderr="", returncode=0)) as run:
            prs = pull_requests_for_head("owner/repo", "docs/plan")
        self.assertEqual(prs[0]["number"], 9)
        self.assertEqual(run.call_args.args[0][2], "repos/owner/repo/pulls?state=all&head=owner:docs%2Fplan&per_page=100")

    def test_reads_first_commit_oid_from_rest_for_review_diff_base(self):
        with patch("pr_metadata.subprocess.run", return_value=SimpleNamespace(
                stdout=json.dumps([{"sha": "first-commit-sha"}]), stderr="", returncode=0)) as run:
            oid = first_commit_oid("owner/repo", 201)
        self.assertEqual(oid, "first-commit-sha")
        self.assertEqual(run.call_args.args[0], ["gh", "api", "repos/owner/repo/pulls/201/commits?per_page=1"])

    def test_first_commit_cli_prints_plain_sha_without_json_quotes(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["pr_metadata.py", "--first-commit", "owner/repo", "201"]), \
                patch("pr_metadata.first_commit_oid", return_value="first-commit-sha"), redirect_stdout(output):
            self.assertEqual(pr_metadata.main(), 0)
        self.assertEqual(output.getvalue(), "first-commit-sha\n")

    def test_metadata_lookup_uses_twelve_second_default_timeout(self):
        with patch("pr_metadata.subprocess.run", return_value=SimpleNamespace(
                stdout=json.dumps({"number": 1, "head": {}, "base": {}}), stderr="", returncode=0)) as run:
            pull_request_metadata("owner/repo", 1)
        self.assertEqual(run.call_args.kwargs["timeout"], 12)

    def test_find_head_one_emits_nothing_when_no_pr_exists(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["pr_metadata.py", "--find-head-one", "owner/repo", "docs/plan"]), \
                patch("pr_metadata.pull_requests_for_head", return_value=[]), redirect_stdout(output):
            self.assertEqual(pr_metadata.main(), 0)
        self.assertEqual(output.getvalue(), "")

    def test_timeout_is_reported_without_traceback(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["pr_metadata.py", "--find-head", "owner/repo", "docs/plan"]), \
                patch("pr_metadata.pull_requests_for_head", side_effect=__import__("subprocess").TimeoutExpired("gh", 12)), \
                redirect_stderr(output):
            self.assertEqual(pr_metadata.main(), 1)
        self.assertIn("timed out", output.getvalue())


if __name__ == "__main__":
    unittest.main()
