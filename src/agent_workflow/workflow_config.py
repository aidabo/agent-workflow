"""Dependency-free loader for the flat workflow.yaml runtime contract."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .providers import NAMES


DEFAULTS: dict[str, Any] = {
    "version": 1,
    "workspace": ".",
    "state_root": ".agent-workflow/state",
    "worker_session": None,
    "monitor_session": "agent-workflow-monitor",
    "orchestrator_session": None,
    # Which agent runs this workspace's @orch bot: claude, codex, deepseek, or all (every CLI agent
    # in agents.yaml, the behavior before 2026-12-30). One workspace = one project, so project1 and
    # project2 can each have their own @orch agent.
    "orchestrator_provider": "all",
    "auto_advance": True,
    "auto_assign": True,
    "auto_resume": True,
    "auto_notify_assignments": True,
    "auto_plan_to_assign": False,
    "max_plan_review_rounds": 3,
    # Days a person's answer may be waited for before the bot shelves the item (0 = never).
    "human_wait_shelve_days": 3,
    "max_merge_waiting_prs": 30,
    # None preserves the existing auto_advance behavior until explicitly configured.
    "auto_continue_after_merge": None,
    "assignment_send_delay": 0.3,
    "review_followup_mode": "blocking",
    "continue_after_review": True,
    "continue_base": "reviewed_head",
    "delete_remote_branch": False,
}


def parse_scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return ""
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "none"}:
        return None
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        return float(value) if "." in value else int(value)
    except ValueError:
        return value


def strip_inline_comment(value: str) -> str:
    text = value.lstrip()
    if text.startswith(("'", '"')):
        quote = text[0]
        closing = text.find(quote, 1)
        if closing >= 0:
            trailing = text[closing + 1:].lstrip()
            if not trailing or trailing.startswith("#"):
                return text[:closing + 1]
        return value.rstrip()
    return value.split(" #", 1)[0].rstrip()


def load_workflow_config(path: Path) -> dict[str, Any]:
    values = dict(DEFAULTS)
    if not path.is_file():
        return values
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw[:1].isspace() or ":" not in stripped:
            raise ValueError(f"workflow config supports flat key/value entries only: line {line_number}")
        key, raw_value = stripped.split(":", 1)
        key = key.strip()
        if key not in DEFAULTS:
            raise ValueError(f"unknown workflow config key: {key}")
        values[key] = parse_scalar(strip_inline_comment(raw_value))
    if values["review_followup_mode"] not in {"none", "blocking", "all"}:
        raise ValueError("review_followup_mode must be none, blocking, or all")
    if values["continue_base"] != "reviewed_head":
        raise ValueError("continue_base must be reviewed_head")
    if values["orchestrator_provider"] not in {"all", *NAMES}:
        raise ValueError("orchestrator_provider must be " + ", ".join(("all", *NAMES[:-1])) + ", or " + NAMES[-1])
    for key in ("auto_plan_to_assign",):
        if not isinstance(values[key], bool):
            raise ValueError(f"{key} must be true or false")
    if values["auto_continue_after_merge"] is not None and not isinstance(values["auto_continue_after_merge"], bool):
        raise ValueError("auto_continue_after_merge must be true, false, or null")
    rounds = values["max_plan_review_rounds"]
    if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= 10:
        raise ValueError("max_plan_review_rounds must be an integer from 1 to 10")
    shelve_days = values["human_wait_shelve_days"]
    if isinstance(shelve_days, bool) or not isinstance(shelve_days, int) or not 0 <= shelve_days <= 60:
        raise ValueError("human_wait_shelve_days must be an integer from 0 to 60")
    merge_waiting_limit = values["max_merge_waiting_prs"]
    if isinstance(merge_waiting_limit, bool) or not isinstance(merge_waiting_limit, int) or not 1 <= merge_waiting_limit <= 30:
        raise ValueError("max_merge_waiting_prs must be an integer from 1 to 30")
    if not isinstance(values["assignment_send_delay"], (int, float)) or values["assignment_send_delay"] < 0:
        raise ValueError("assignment_send_delay must be zero or greater")
    return values


def workflow_config_path(workspace: Path, configured: str | Path | None = None) -> Path:
    """Resolve explicit --config / AGENT_WORKFLOW_CONFIG before workspace defaults."""
    value = configured or os.environ.get("AGENT_WORKFLOW_CONFIG")
    if value:
        return Path(value).expanduser().resolve()
    return Path(workspace).expanduser().resolve() / "workflow.yaml"


def load_workspace_workflow_config(workspace: Path, configured: str | Path | None = None) -> dict[str, Any]:
    return load_workflow_config(workflow_config_path(workspace, configured))
