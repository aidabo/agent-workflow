import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cross-review"))

import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first
from pr_metadata import pull_request_metadata


class CrossReviewPrMetadataTests(unittest.TestCase):
    def test_reads_rest_pull_and_first_commit_and_normalizes_fields(self):
        calls = []
        responses = [
            {
                "number": 199,
                "title": "Plan",
                "state": "open",
                "head": {"sha": "head-sha", "ref": "docs/plan", "repo": {"full_name": "owner/repo"}},
                "base": {"ref": "main", "repo": {"full_name": "owner/repo"}},
                "body": "body",
                "labels": [{"name": "author:codex"}],
                "user": {"login": "owner"},
            },
            [{"sha": "first-sha"}],
        ]

        def run(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(stdout=json.dumps(responses[len(calls) - 1]), stderr="", returncode=0)

        with patch("pr_metadata.subprocess.run", side_effect=run):
            result = pull_request_metadata("owner/repo", 199)

        self.assertEqual(calls, [
            ["gh", "api", "repos/owner/repo/pulls/199"],
            ["gh", "api", "repos/owner/repo/pulls/199/commits?per_page=1"],
        ])
        self.assertEqual(result["state"], "OPEN")
        self.assertEqual(result["headRefOid"], "head-sha")
        self.assertEqual(result["baseRefName"], "main")
        self.assertEqual(result["commits"], [{"oid": "first-sha"}])
        self.assertFalse(result["isCrossRepository"])

    def test_missing_head_repo_fails_closed_as_cross_repository(self):
        responses = [
            {"number": 1, "head": {"repo": None}, "base": {"repo": {"full_name": "owner/repo"}}},
            [],
        ]

        def run(_command, **_kwargs):
            return SimpleNamespace(stdout=json.dumps(responses.pop(0)), stderr="", returncode=0)

        with patch("pr_metadata.subprocess.run", side_effect=run):
            result = pull_request_metadata("owner/repo", 1)

        self.assertTrue(result["isCrossRepository"])
        self.assertEqual(result["commits"], [])


if __name__ == "__main__":
    unittest.main()
