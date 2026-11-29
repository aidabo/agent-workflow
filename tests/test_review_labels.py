import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cross-review"))

from sync_labels import LABELS, REVIEW_STATES, classify_review_label


def report(verdict: str, tests: str = "- exit=0: make test", secrets: str = "none") -> str:
    return f"# review\n\n- tests: {tests}\n- secrets: {secrets}\n\n## 判定\n{verdict} — result\n"


class ReviewLabelTests(unittest.TestCase):
    def test_each_review_state_has_a_distinct_color(self):
        colors = [color for _label, color in LABELS.values()]
        self.assertEqual(len(colors), len(set(colors)))
        self.assertNotIn("followup-active", REVIEW_STATES)

    def test_review_label_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = root / "reports"
            state = root / "state"
            reports.mkdir()
            state.mkdir()
            reviewers = ["claude", "deepseek"]
            self.assertEqual(classify_review_label(reports, state, "repo", 1, "abcd", reviewers), "review-pending")
            (reports / "repo-pr1-abcd-claude.md").write_text(report("APPROVE"))
            self.assertEqual(classify_review_label(reports, state, "repo", 1, "abcd", reviewers), "review-pending")
            (reports / "repo-pr1-abcd-deepseek.md").write_text(report("CHANGES_REQUESTED"))
            self.assertEqual(classify_review_label(reports, state, "repo", 1, "abcd", reviewers), "changes-requested")
            (reports / "repo-pr1-abcd-deepseek.md").write_text(report("APPROVE"))
            self.assertEqual(classify_review_label(reports, state, "repo", 1, "abcd", reviewers), "approved")
            (state / "repo-1.limit").write_text("limit")
            self.assertEqual(classify_review_label(reports, state, "repo", 1, "abcd", reviewers), "needs-you")

    def test_failed_tests_override_approve(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "state").mkdir()
            (root / "reports/repo-pr1-abcd-claude.md").write_text(report("APPROVE", tests="- exit=1: make test"))
            self.assertEqual(classify_review_label(root / "reports", root / "state", "repo", 1, "abcd", ["claude"]), "changes-requested")

    def test_secret_finding_overrides_approve(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "state").mkdir()
            (root / "reports/repo-pr1-abcd-claude.md").write_text(report("APPROVE", secrets="2 found"))
            self.assertEqual(classify_review_label(root / "reports", root / "state", "repo", 1, "abcd", ["claude"]), "changes-requested")

    def test_comment_verdict_maps_to_reviewed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "state").mkdir()
            (root / "reports/repo-pr1-abcd-claude.md").write_text(report("COMMENT"))
            self.assertEqual(classify_review_label(root / "reports", root / "state", "repo", 1, "abcd", ["claude"]), "reviewed")

    def test_successful_command_name_containing_error_is_not_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "state").mkdir()
            (root / "reports/repo-pr1-abcd-claude.md").write_text(report("APPROVE", tests="- exit=0: test_errors.py"))
            self.assertEqual(classify_review_label(root / "reports", root / "state", "repo", 1, "abcd", ["claude"]), "approved")


if __name__ == "__main__":
    unittest.main()
