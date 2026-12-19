import sys
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cross-review"))

from sync_labels import LABELS, REVIEW_STATES, classify_review_label, sync_labels


def report(verdict: str, tests: str = "- exit=0: make test", secrets: str = "none") -> str:
    return f"# review\n\n- tests: {tests}\n- secrets: {secrets}\n\n## 判定\n{verdict} — result\n"


class ReviewLabelTests(unittest.TestCase):
    def test_sync_repairs_provider_and_author_labels_from_runtime_identity(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if command[:4] == ["gh", "pr", "view", "17"]:
                return SimpleNamespace(stdout='{"baseRefName":"develop","labels":[]}', returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "approved", "deepseek")

        edit_commands = [command for command in calls if command[:3] == ["gh", "pr", "edit"]]
        added = {command[index + 1] for command in edit_commands
                 for index, value in enumerate(command[:-1])
                 if value == "--add-label"}
        self.assertTrue({"author:deepseek", "provider:deepseek", "base:develop"}.issubset(added))
        self.assertEqual(sum(command[:4] == ["gh", "pr", "view", "17"] for command in calls), 1)

    def test_sync_removes_conflicting_author_and_provider_labels(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if command[:4] == ["gh", "pr", "view", "17"]:
                return SimpleNamespace(stdout=json.dumps({"baseRefName": "main", "labels": [
                    {"name": "author:codex"}, {"name": "provider:codex"},
                ]}), returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "approved", "deepseek")

        edit_commands = [command for command in calls if command[:3] == ["gh", "pr", "edit"]]
        removed = {command[index + 1] for command in edit_commands
                   for index, value in enumerate(command[:-1]) if value == "--remove-label"}
        added = {command[index + 1] for command in edit_commands
                 for index, value in enumerate(command[:-1]) if value == "--add-label"}
        self.assertEqual(removed, {"author:codex", "provider:codex"})
        self.assertTrue({"author:deepseek", "provider:deepseek"}.issubset(added))

    def test_unknown_provider_does_not_add_identity_labels(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if command[:4] == ["gh", "pr", "view", "17"]:
                return SimpleNamespace(stdout='{"baseRefName":"main","labels":[]}', returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        for provider in ("unknown", ""):
            calls.clear()
            with patch("sync_labels.subprocess.run", side_effect=run):
                sync_labels("owner/repo", 17, "approved", provider)

            edits = [command for command in calls if command[:3] == ["gh", "pr", "edit"]]
            self.assertFalse(any(value in {"author:unknown", "provider:unknown"}
                                 for command in edits for value in command))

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
