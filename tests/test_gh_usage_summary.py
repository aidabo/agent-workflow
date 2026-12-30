import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

import _live_env_guard  # noqa: E402,F401
from gh_usage_summary import calls  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
