"""cross-review.sh runs gemini read-only and turns its stream-json into the report body (fake gemini, no login)."""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "cross-review" / "cross-review.sh").read_text(encoding="utf-8")


def function(name: str) -> str:
    """The shell function `name` from cross-review.sh (from `name() {` to the closing `}` line)."""
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SCRIPT, re.S | re.M).group(0)


FAKE_GEMINI = r"""#!/bin/sh
printf '%s\n' "$@" > "$ARGS_FILE"
pwd > "$PWD_FILE"
cat <<'J'
{"type":"init","session_id":"s","model":"m"}
{"type":"message","role":"user","content":"review"}
{"type":"tool_use","tool_name":"read_file","tool_id":"t1","parameters":{"file_path":"a.py"}}
{"type":"tool_result","tool_id":"t1","status":"success"}
{"type":"message","role":"assistant","content":"## 指摘\n","delta":true}
{"type":"message","role":"assistant","content":"なし","delta":true}
{"type":"result","status":"%STATUS%","stats":{}}
J
"""


class GeminiReviewerTest(unittest.TestCase):
    def run_reviewer(self, status: str) -> tuple[int, str, list[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "bin").mkdir()
            (tmp / "wt").mkdir()
            fake = tmp / "bin" / "gemini"
            fake.write_text(FAKE_GEMINI.replace("%STATUS%", status))
            fake.chmod(0o755)
            (tmp / "prompt").write_text("review this PR\n")
            script = (function("stream_result") + function("gemini_result") + function("run_reviewer")
                      + 'run_reviewer gemini "$OUT"\n')
            env = {**os.environ, "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "ARGS_FILE": str(tmp / "args"),
                   "PWD_FILE": str(tmp / "pwd"), "OUT": str(tmp / "out.md"), "prompt_file": str(tmp / "prompt"),
                   "review_wt": str(tmp / "wt"), "work": str(tmp), "REVIEW_NICE": "0", "REVIEW_TIMEOUT": "30"}
            code = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30).returncode
            out = (tmp / "out.md").read_text() if (tmp / "out.md").exists() else ""
            return code, out, (tmp / "args").read_text().splitlines(), (tmp / "pwd").read_text().strip()

    def test_read_only_command_and_report_body(self):
        code, out, args, cwd = self.run_reviewer("success")
        self.assertEqual(code, 0)
        self.assertEqual(out, "## 指摘\nなし\n")
        self.assertEqual(args, ["--approval-mode", "plan", "--skip-trust", "--output-format", "stream-json",
                                "-p", "review this PR"])
        self.assertTrue(cwd.endswith("/wt"))

    def test_failed_result_is_not_a_report(self):
        code, out, _, _ = self.run_reviewer("error")
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")

    def test_missing_gemini_is_skipped_before_review(self):
        self.assertIn('if [[ "$r" == gemini ]] && ! command -v gemini', SCRIPT)


if __name__ == "__main__":
    unittest.main()
