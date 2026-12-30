import fcntl
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _live_env_guard  # noqa: E402,F401
from agent_workflow import orch_tick  # noqa: E402
from agent_workflow.orchestrator_queue import run_controller  # noqa: E402


def ok(*_args, **_kwargs):
    return subprocess.CompletedProcess([], 0, stdout='{"ok": true}', stderr="")


class OrchTickTest(unittest.TestCase):
    """S2 (2026-12-30): the controller drives the workflow without the monitor."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        self.workspace = Path(self.tmp.name)

    def test_tick_runs_sweep_advance_and_pipeline_in_order_and_writes_stamp(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return ok()
        value = orch_tick.run_tick(self.workspace, self.root, state_root=str(self.root),
                                   agents=["claude"], runner=runner, interval=60)
        self.assertEqual([c[1] for c in calls], ["sweep", "advance", "workflow-pipeline-advance"])
        self.assertIn("--assign-agent", calls[1])
        self.assertNotIn("--assign-agent", calls[0])
        self.assertEqual(calls[0][calls[0].index("--state-root") + 1], str(self.root))
        stamp = json.loads((self.root / "orch-tick.json").read_text())
        self.assertEqual(stamp["driver"], "controller")
        self.assertEqual(stamp["steps"]["advance"]["returncode"], 0)
        self.assertEqual(value["steps"]["sweep"]["returncode"], 0)

    def test_step_failure_does_not_stop_later_steps(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command[1])
            if command[1] == "sweep":
                raise subprocess.TimeoutExpired(command, 15)
            return ok()
        value = orch_tick.run_tick(self.workspace, self.root, runner=runner)
        self.assertEqual(calls, ["sweep", "advance", "workflow-pipeline-advance"])
        self.assertEqual(value["steps"]["sweep"], {"error": "TimeoutExpired"})

    def test_kill_switch_skips_everything(self):
        self.root.mkdir(parents=True)
        (self.root / "automation.disabled").touch()
        with patch.object(orch_tick.subprocess, "run") as run:
            self.assertEqual(orch_tick.run_tick(self.workspace, self.root), {"skipped": "automation_disabled"})
        run.assert_not_called()

    def test_second_driver_is_skipped_while_lock_is_held(self):
        self.root.mkdir(parents=True)
        with (self.root / "orch-tick.lock").open("a") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            with patch.object(orch_tick.subprocess, "run") as run:
                self.assertEqual(orch_tick.run_tick(self.workspace, self.root), {"skipped": "locked"})
            run.assert_not_called()

    def test_monitor_yields_only_while_controller_stamp_is_fresh(self):
        self.root.mkdir(parents=True)
        self.assertFalse(orch_tick.controller_ticking(self.root))
        now = time.time()
        (self.root / "orch-tick.json").write_text(json.dumps({"at": now - 100, "driver": "controller", "interval": 60}))
        self.assertTrue(orch_tick.controller_ticking(self.root, now=now))
        self.assertFalse(orch_tick.controller_ticking(self.root, now=now + 200))
        (self.root / "orch-tick.json").write_text(json.dumps({"at": now, "driver": "monitor", "interval": 60}))
        self.assertFalse(orch_tick.controller_ticking(self.root, now=now))

    def test_malformed_stamp_does_not_raise(self):
        self.root.mkdir(parents=True)
        for bad in ({"at": time.time(), "driver": "controller", "interval": {"x": 1}},
                    {"at": "nan", "driver": "controller", "interval": 60},
                    {"at": [], "driver": "controller"}):
            (self.root / "orch-tick.json").write_text(json.dumps(bad))
            self.assertFalse(orch_tick.controller_ticking(self.root))

    def test_full_pipeline_output_is_returned_but_not_stored(self):
        long_json = json.dumps({"plans": ["x" * 100] * 80}, indent=2)
        self.assertGreater(len(long_json), 4000)
        def runner(command, **kwargs):
            return subprocess.CompletedProcess([], 0, stdout=long_json if command[1] == "workflow-pipeline-advance" else "", stderr="")
        value = orch_tick.run_tick(self.workspace, self.root, runner=runner)
        self.assertEqual(json.loads(value["pipeline_stdout"]), json.loads(long_json))
        self.assertNotIn("pipeline_stdout", (self.root / "orch-tick.json").read_text())

    def test_interval_env(self):
        with patch.dict("os.environ", {"AGENT_WORKFLOW_ORCH_TICK_INTERVAL": "0"}):
            self.assertEqual(orch_tick.tick_interval(), 0.0)
        with patch.dict("os.environ", {"AGENT_WORKFLOW_ORCH_TICK_INTERVAL": "x"}):
            self.assertEqual(orch_tick.tick_interval(), orch_tick.DEFAULT_INTERVAL)

    def test_controller_once_runs_one_tick(self):
        with patch("agent_workflow.orchestrator_queue.process_once", return_value=[]), \
                patch.object(orch_tick.subprocess, "run", side_effect=ok) as run:
            run_controller(self.root, expected_workspace=self.workspace, once=True, tick_interval=60)
        self.assertEqual(run.call_count, 3)
        self.assertTrue((self.root / "orch-tick.json").exists())
        # review #262: the controller cannot see tmux panes, so it never assigns agents
        self.assertFalse(any("--assign-agent" in call.args[0] for call in run.call_args_list))

    def test_controller_tick_off(self):
        with patch("agent_workflow.orchestrator_queue.process_once", return_value=[]), \
                patch.object(orch_tick.subprocess, "run") as run:
            run_controller(self.root, expected_workspace=self.workspace, once=True, tick_interval=0)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
