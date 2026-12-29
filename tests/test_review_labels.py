import sys
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cross-review"))

from sync_labels import LABELS, REVIEW_STATES, classify_review_label, main, resolve_author, sync_labels
from gh_api_guard import ApiLockTimeout


def report(verdict: str, tests: str = "- exit=0: make test", secrets: str = "none") -> str:
    return f"# review\n\n- tests: {tests}\n- secrets: {secrets}\n\n## 判定\n{verdict} — result\n"


class ReviewLabelTests(unittest.TestCase):
    @staticmethod
    def label_changes(calls):
        added = set()
        removed = set()
        for command, kwargs in calls:
            if command[:4] == ["gh", "api", "-X", "POST"]:
                added.update(json.loads(kwargs["input"])["labels"])
            if command[:4] == ["gh", "api", "-X", "DELETE"]:
                removed.add(unquote(command[-1].rsplit("/", 1)[-1]))
        return added, removed

    def test_sync_repairs_provider_and_author_labels_from_runtime_identity(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout='{"base":{"ref":"develop"},"labels":[]}', returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "approved", "deepseek")

        added, removed = self.label_changes(calls)
        self.assertTrue({"author:deepseek", "provider:deepseek", "base:develop"}.issubset(added))
        self.assertEqual(removed, set())
        self.assertEqual(sum(command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"] for command, _ in calls), 1)

    def test_sync_with_existing_labels_only_reads_pr_metadata(self):
        calls = []
        def run(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(stdout=json.dumps({"base": {"ref": "main"}, "labels": [
                {"name": name} for name in ("workflow:approved", "author:codex", "provider:codex", "base:main")
            ]}), returncode=0)
        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "approved", "codex")
        self.assertEqual([command for command, _ in calls], [["gh", "api", "repos/owner/repo/pulls/17"]])

    def test_busy_optional_label_sync_is_deferred_without_cache_or_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            with patch("sys.argv", ["sync_labels.py", "--repo", "owner/repo", "--pr", "17",
                                    "--repo-name", "repo", "--head", "abcdef12", "--provider", "codex",
                                    "--report-dir", tmp, "--state-dir", str(state), "--state", "approved"]), \
                    patch("sync_labels.sync_labels", side_effect=ApiLockTimeout(["gh", "api"], 1)), \
                    redirect_stderr(StringIO()):
                self.assertEqual(main(), 0)
            self.assertFalse(list(state.glob("*.workflow-review-label")))

    def test_sync_removes_conflicting_author_and_provider_labels(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout=json.dumps({"base": {"ref": "main"}, "labels": [
                    {"name": "author:codex"}, {"name": "provider:codex"},
                ]}), returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "approved", "deepseek")

        added, removed = self.label_changes(calls)
        self.assertEqual(removed, {"author:codex", "provider:codex"})
        self.assertTrue({"author:deepseek", "provider:deepseek"}.issubset(added))

    def test_unknown_provider_does_not_add_identity_labels(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout='{"base":{"ref":"main"},"labels":[]}', returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        for provider in ("unknown", ""):
            calls.clear()
            with patch("sync_labels.subprocess.run", side_effect=run):
                sync_labels("owner/repo", 17, "approved", provider)

            added, removed = self.label_changes(calls)
            self.assertFalse({"author:unknown", "provider:unknown"} & (added | removed))

    def test_empty_provider_infers_one_author_and_repairs_provider_label(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout=json.dumps({"base": {"ref": "main"}, "labels": [
                    {"name": "author:codex"}, {"name": "provider:deepseek"},
                ]}), returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "approved", "")

        added, removed = self.label_changes(calls)
        self.assertEqual(removed, {"provider:deepseek"})
        self.assertIn("provider:codex", added)
        self.assertNotIn("author:codex", removed)

    def test_multiple_author_labels_do_not_trigger_identity_changes(self):
        calls = []
        warnings = StringIO()

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout=json.dumps({"base": {"ref": "main"}, "labels": [
                    {"name": "author:codex"}, {"name": "author:deepseek"},
                    {"name": "provider:codex"},
                ]}), returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run), redirect_stderr(warnings):
            sync_labels("owner/repo", 17, "approved", "")

        added, removed = self.label_changes(calls)
        identity_args = {value for value in added | removed if value.startswith(("author:", "provider:"))}
        self.assertEqual(identity_args, set())
        self.assertIn("found: codex, deepseek", warnings.getvalue())

    def test_invalid_author_label_does_not_trigger_identity_changes(self):
        calls = []
        warnings = StringIO()

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout=json.dumps({"base": {"ref": "main"}, "labels": [
                    {"name": "author:foo"}, {"name": "provider:codex"},
                ]}), returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run), redirect_stderr(warnings):
            sync_labels("owner/repo", 17, "approved", "")

        added, removed = self.label_changes(calls)
        self.assertFalse({value for value in added | removed if value.startswith(("author:", "provider:"))})
        self.assertIn("found: foo", warnings.getvalue())

    def test_author_inference_requires_one_recognized_label(self):
        self.assertEqual(resolve_author([{"name": "author:codex"}]), "codex")
        warnings = StringIO()
        with redirect_stderr(warnings):
            self.assertEqual(resolve_author([
                {"name": "author:codex"}, {"name": "author:deepseek"},
            ]), "unknown")
        self.assertIn("pass --author", warnings.getvalue())

    def test_cross_review_rejects_invalid_author_override(self):
        result = subprocess.run(
            ["bash", str(ROOT / "cross-review/cross-review.sh"), "repo", "1", "--author", "typo"],
            capture_output=True, text=True, env={**os.environ, "CROSS_REVIEW_CONFIG": "/dev/null"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid --author", result.stderr)

    def test_each_review_state_has_a_distinct_color(self):
        colors = [color for _label, color in LABELS.values()]
        self.assertEqual(len(colors), len(set(colors)))
        self.assertEqual(LABELS["reviewed"], ("workflow:reviewed", "D29922"))
        self.assertNotIn("followup-active", REVIEW_STATES)

    def test_reviewed_label_is_described_as_needing_human_decision(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout='{"base":{"ref":"main"},"labels":[]}', returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "reviewed", "codex")

        reviewed = next(command for command in calls if command[:3] == ["gh", "label", "create"]
                        and command[3] == "workflow:reviewed")
        description = reviewed[reviewed.index("--description") + 1]
        self.assertIn("human decision required", description)
        self.assertIn("not approved", description)

    def test_label_delete_404_is_treated_as_already_removed(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout=json.dumps({"base": {"ref": "main"}, "labels": [
                    {"name": "author:claude"}, {"name": "provider:claude"},
                    {"name": "workflow:reviewed"},
                ]}), returncode=0, stderr="")
            if command[:4] == ["gh", "api", "-X", "DELETE"]:
                return SimpleNamespace(stdout="", stderr="gh: Label does not exist (HTTP 404)", returncode=1)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run):
            sync_labels("owner/repo", 17, "approved", "codex")

        self.assertTrue(any(command[:4] == ["gh", "api", "-X", "DELETE"] for command, _ in calls))

    def test_non_404_label_delete_failure_is_preserved(self):
        def run(command, **kwargs):
            if command[:3] == ["gh", "api", "repos/owner/repo/pulls/17"]:
                return SimpleNamespace(stdout=json.dumps({"base": {"ref": "main"}, "labels": [
                    {"name": "author:claude"}, {"name": "provider:claude"},
                ]}), returncode=0, stderr="")
            if command[:4] == ["gh", "api", "-X", "DELETE"]:
                return SimpleNamespace(stdout="", stderr="HTTP 500", returncode=1)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with patch("sync_labels.subprocess.run", side_effect=run), self.assertRaises(subprocess.CalledProcessError):
            sync_labels("owner/repo", 17, "approved", "codex")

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
            self.assertEqual(classify_review_label(reports, state, "repo", 1, "abcd", reviewers), "approved")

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
