"""@orch tick: the controller moves the workflow forward on its own (docs/automation-redesign.md S2).

Before 2026-12-30 only the monitor's refresh loop called sweep / advance / workflow-pipeline-advance,
so the workflow stopped whenever the monitor was closed. The controller now runs the same steps
every `AGENT_WORKFLOW_ORCH_TICK_INTERVAL` seconds (default 60, 0 = off).

One machine-local lock (`<state root>/orch-tick.lock`) makes sure only one driver runs a tick at a
time. The monitor checks `orch-tick.json`: while the controller has ticked recently, the monitor
skips these steps and only shows the state. Steps that need tmux pane idleness (assign-plan-work,
assignment delivery) stay in the monitor until S3.

`<state root>/automation.disabled` stops every tick (the single kill switch, see S3).

The controller passes no agents to `advance`: whether a worker pane is free is only known from
tmux, so assignment stays in the monitor (idle_auto_assign_agents → assign-ready) for now.
"""

from __future__ import annotations

import fcntl
import math
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Callable, Iterable

ROOT = Path(__file__).resolve().parents[2]
STATUS_BIN = ROOT / "bin" / "agent-status"
DEFAULT_INTERVAL = 60.0
STEPS: tuple[tuple[str, float], ...] = (
    ("sweep", 15.0),
    ("advance", 15.0),
    ("workflow-pipeline-advance", 210.0),
)

Runner = Callable[..., subprocess.CompletedProcess]


def tick_interval() -> float:
    try:
        return max(0.0, float(os.environ.get("AGENT_WORKFLOW_ORCH_TICK_INTERVAL", str(DEFAULT_INTERVAL))))
    except ValueError:
        return DEFAULT_INTERVAL


def automation_disabled(root: Path) -> bool:
    return (root / "automation.disabled").exists()


def stamp_path(root: Path) -> Path:
    return root / "orch-tick.json"


def read_stamp(root: Path) -> dict:
    try:
        value = json.loads(stamp_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def controller_ticking(root: Path, now: float | None = None) -> bool:
    """True while the controller ticked within three intervals, so the monitor need not drive."""
    value = read_stamp(root)
    if value.get("driver") != "controller":
        return False
    try:
        interval = float(value.get("interval") or DEFAULT_INTERVAL)
        at = float(value.get("at", 0))
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(interval) and math.isfinite(at)):
        return False
    return ((now if now is not None else time.time()) - at) < max(30.0, interval * 3)


def _command(workspace: Path, state_root: str, step: str, agents: Iterable[str]) -> list[str]:
    command = [str(STATUS_BIN), step, "--workspace", str(workspace)]
    if state_root:
        command.extend(("--state-root", state_root))
    if step == "advance":
        for agent in agents:
            command.extend(("--assign-agent", agent))
    return command


def run_tick(workspace: Path, root: Path, *, state_root: str = "", agents: Iterable[str] = (),
             driver: str = "controller", interval: float | None = None,
             runner: Runner | None = None) -> dict:
    """Run one tick. Returns {"skipped": reason} or {"steps": {...}}; never raises for a step failure."""
    if automation_disabled(root):
        return {"skipped": "automation_disabled"}
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / "orch-tick.lock"
    agents = list(agents)
    runner = runner or subprocess.run
    with lock_path.open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"skipped": "locked"}
        steps: dict[str, dict] = {}
        pipeline_stdout = ""
        for step, timeout in STEPS:
            try:
                result = runner(_command(workspace, state_root, step, agents),
                                capture_output=True, text=True, timeout=timeout, check=False)
                steps[step] = {"returncode": result.returncode}
                if step == "workflow-pipeline-advance":
                    pipeline_stdout = result.stdout or ""
            except (OSError, subprocess.TimeoutExpired) as exc:
                steps[step] = {"error": type(exc).__name__}
        value = {"at": time.time(), "driver": driver,
                 "interval": tick_interval() if interval is None else interval, "steps": steps}
        temporary = stamp_path(root).with_suffix(".json.tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, stamp_path(root))
        # The caller gets the whole pipeline output (it can be long JSON); the stamp keeps only codes.
        return {**value, "pipeline_stdout": pipeline_stdout}
