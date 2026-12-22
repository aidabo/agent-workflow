import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cross-review"))

import _live_env_guard  # noqa: E402,F401
from pr_list import selected_pr_numbers


class PullRequestListTests(unittest.TestCase):
    def test_filters_draft_and_excluded_labels(self):
        prs = [
            {"number": 1, "isDraft": False, "labels": []},
            {"number": 2, "isDraft": True, "labels": []},
            {"number": 3, "isDraft": False, "labels": [{"name": "no-cross-review"}]},
            {"number": 4, "isDraft": False, "labels": [{"name": "automation:auto-merge"}]},
        ]
        self.assertEqual(selected_pr_numbers(prs, exclude_labels={"no-cross-review"}, exclude_drafts=True), [1, 4])
        self.assertEqual(selected_pr_numbers(prs, label="automation:auto-merge"), [4])


if __name__ == "__main__":
    unittest.main()
