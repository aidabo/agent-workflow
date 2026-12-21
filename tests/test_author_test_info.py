import sys
import subprocess
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cross-review"))
from author_tests import extract


class AuthorTestInfoTests(unittest.TestCase):
    def test_extracts_current_head_test_report(self):
        result = extract(
            "## Summary\nbody\n\n## Author test report\n"
            "- Head: `abcdef0123456789`\n- `make check` — passed\n\n## Other\nignored",
            "abcdef0123456789abcdef0123456789abcdef01",
        )
        self.assertEqual(result["status"], "current")
        self.assertIn("make check", result["text"])
        self.assertNotIn("ignored", result["text"])

    def test_canonical_report_wins_over_earlier_generic_tests_section(self):
        result = extract(
            "## Tests\n- Added tests for SHA 1111111\n\n"
            "## Author test report\n- Head: `abcdef0123456789`\n- make check — PASS",
            "abcdef0123456789abcdef0123456789abcdef01",
        )
        self.assertEqual(result["status"], "current")
        self.assertIn("make check", result["text"])
        self.assertNotIn("Added tests", result["text"])

    def test_matching_head_report_wins_over_earlier_stale_canonical_section(self):
        result = extract(
            "## Author tests\n- Head: `1111111`\n- old run\n\n"
            "## Author test report\n- Head: `abcdef0123456789`\n- current run",
            "abcdef0123456789abcdef0123456789abcdef01",
        )
        self.assertEqual(result["status"], "current")
        self.assertIn("current run", result["text"])

    def test_fenced_shell_comment_and_nested_heading_do_not_end_section(self):
        result = extract(
            "## Author test report\n```bash\n# run tests\nmake check\n```\n"
            "### Commands\n- Head: `abcdef0123456789`\n- PASS\n\n## Other\nignored",
            "abcdef0123456789abcdef0123456789abcdef01",
        )
        self.assertEqual(result["status"], "current")
        self.assertIn("# run tests", result["text"])
        self.assertIn("Head:", result["text"])
        self.assertNotIn("ignored", result["text"])

    def test_marks_report_for_older_head_stale(self):
        result = extract("## Author tests\nHead: 1111111\nmake test passed", "2222222")
        self.assertEqual(result["status"], "stale")

    def test_accepts_existing_verification_heading(self):
        result = extract("## Verification\n- Head: `abcdef0`\n- `make check` — passed", "abcdef012345")
        self.assertEqual(result["status"], "current")

    def test_marks_report_without_head_unverified(self):
        result = extract("## テスト結果（作者申告）\n- `pytest` 成功", "a" * 40)
        self.assertEqual(result["status"], "missing-head")

    def test_does_not_match_report_when_current_head_is_empty(self):
        result = extract("## Author test report\n- Head: `abcdef0`\n- PASS", "")
        self.assertEqual(result["status"], "missing-current-head")

    def test_accepts_bold_head_label_and_truncates_report_text(self):
        result = extract("## Author test report\n- **Head**: 0123456\n" + "x" * 5000, "0123456abcdef")
        self.assertEqual(result["status"], "current")
        self.assertLessEqual(len(result["text"]), 4000)

    def test_protocol_example_sha_is_accepted(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        result = extract(f"## Author test report\n- Head: `{sha}`\n- make check — PASS", sha)
        self.assertEqual(result["status"], "current")

    def test_shell_fields_preserve_multiline_report_text(self):
        sha = "abcdef0123456789abcdef0123456789abcdef01"
        result = subprocess.run(
            [sys.executable, str(ROOT / "cross-review/author_tests.py"), "--shell-fields", sha],
            input=f"## Author test report\n- Head: `{sha}`\n- make check — PASS".encode(),
            check=True, capture_output=True, text=False,
        )
        status, text, empty = result.stdout.split(b"\0")
        self.assertEqual(status, b"current")
        self.assertIn(b"make check", text)
        self.assertEqual(empty, b"")

    def test_reports_missing_section(self):
        self.assertEqual(extract("## Summary\nNo tests listed", "a" * 40),
                         {"status": "not-reported", "text": ""})


if __name__ == "__main__":
    unittest.main()
