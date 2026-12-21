import sys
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

    def test_marks_report_for_older_head_stale(self):
        result = extract("## Author tests\nHead: 1111111\nmake test passed", "2222222")
        self.assertEqual(result["status"], "stale")

    def test_accepts_existing_verification_heading(self):
        result = extract("## Verification\n- Head: `abcdef0`\n- `make check` — passed", "abcdef012345")
        self.assertEqual(result["status"], "current")

    def test_marks_report_without_head_unverified(self):
        result = extract("## テスト結果（作者申告）\n- `pytest` 成功", "a" * 40)
        self.assertEqual(result["status"], "missing-head")

    def test_reports_missing_section(self):
        self.assertEqual(extract("## Summary\nNo tests listed", "a" * 40),
                         {"status": "not-reported", "text": ""})


if __name__ == "__main__":
    unittest.main()
