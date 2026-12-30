import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "src"))

import _live_env_guard  # noqa: E402,F401
from agent_workflow import next_actor  # noqa: E402


class NextActorTest(unittest.TestCase):
    """S4 (2026-12-30): every stage says who moves next."""

    def test_every_stage_returned_by_workflow_stage_is_in_the_table(self):
        source = (ROOT / "src/agent_workflow/status.py").read_text(encoding="utf-8")
        body = source[source.index("def _workflow_stage("):]
        body = body[:body.index("\ndef ", 1)]
        stages = set()
        for line in body.splitlines():
            if "return" in line:
                stages.update(re.findall(r'(?:return \(?|else \()"([a-z_]+)", "', line))
        self.assertTrue(stages)
        self.assertEqual(stages - set(next_actor.STAGES), set())

    def test_human_stages_are_only_the_two_gates(self):
        human = {stage for stage, (actor, _, _) in next_actor.STAGES.items() if actor == next_actor.HUMAN}
        self.assertEqual(human, {"plan_human_review", "code_human_review"})

    def test_stage_actor_and_overdue(self):
        self.assertEqual(next_actor.stage_actor("plan_human_review")["next_actor"], "human")
        with self.assertRaises(KeyError):
            next_actor.stage_actor("unknown")
        now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        self.assertTrue(next_actor.overdue(1, "2026-12-30T10:00:00+00:00", now))
        self.assertFalse(next_actor.overdue(1, "2026-12-30T11:30:00Z", now))
        self.assertFalse(next_actor.overdue(None, "2020-01-01T00:00:00+00:00", now))
        self.assertFalse(next_actor.overdue(1, "not a date", now))
        self.assertFalse(next_actor.overdue(1, None, now))


if __name__ == "__main__":
    unittest.main()
