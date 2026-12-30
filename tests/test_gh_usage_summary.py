import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

import _live_env_guard  # noqa: E402,F401
import csv, io, tempfile, contextlib  # noqa: E402
from gh_usage_summary import calls, main  # noqa: E402


def row(t, used, reset):
    return {"time": str(t), "core_used": str(used), "core_reset": str(reset),
            "graphql_used": "0", "graphql_reset": str(reset)}


class GhUsageSummaryTest(unittest.TestCase):
    def test_counts_growth_and_restarts_after_reset(self):
        base = 1767052800  # some hour boundary
        rows = [row(base, 100, 1), row(base + 300, 160, 1), row(base + 600, 220, 1),
                row(base + 900, 30, 2)]  # quota reset: new window counted from 0
        self.assertEqual(sum(calls(rows, "core").values()), 60 + 60 + 30)

    def test_never_negative(self):
        rows = [row(0, 100, 1), row(300, 90, 1)]
        self.assertEqual(sum(calls(rows, "core").values()), 0)


    def test_summary_divides_by_elapsed_time_and_reports_gaps(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as stream:
            writer = csv.writer(stream)
            writer.writerow(["time", "core_used", "core_limit", "core_reset", "graphql_used", "graphql_limit", "graphql_reset"])
            # two hours, one sample missing (gap at 3600 → 5400)
            for t, used in ((0, 0), (1800, 100), (3600, 200), (5400, 300), (7200, 400)):
                if t == 3600:
                    continue
                writer.writerow([t, used, 5000, 1, 0, 5000, 1])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(stream.name)
        text = out.getvalue()
        self.assertIn("| 1 時間の平均 | 200 |", text)
        self.assertIn("期間 2.0 時間・記録 4 回・抜け 1 回", text)


if __name__ == "__main__":
    unittest.main()
