from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from pathlib import Path

SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def short_text(value: object, limit: int = 64) -> str:
    text = CONTROL_CHARS.sub("", str(value or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def truncate_display(text: str, limit: int) -> str:
    if display_width(text) <= limit:
        return text
    out: list[str] = []
    used = 0
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if used + char_width > max(0, limit - 1):
            break
        out.append(char)
        used += char_width
    return "".join(out) + "…"


def state_root() -> Path:
    explicit = os.environ.get("AGENT_WORKFLOW_STATE_ROOT")
    if explicit:
        return Path(explicit).expanduser()
    workspace = Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE", os.getcwd())).expanduser()
    return workspace / ".agent-workflow" / "state"


def task_records(root: Path | None = None) -> list[dict]:
    directory = root or state_root()
    records: list[dict] = []
    for path in sorted((directory / "tasks").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            records.append({"task_id": path.stem, "state": "unknown", "error": True})
            continue
        if not isinstance(record, dict):
            records.append({"task_id": path.stem, "state": "unknown", "error": True})
            continue
        record.setdefault("task_id", path.stem)
        records.append(record)
    return sorted(records, key=lambda item: (item.get("updated_at", ""), item.get("task_id", "")), reverse=True)


def state_records(kind: str, root: Path | None = None) -> list[dict]:
    directory = (root or state_root()) / kind
    records = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def status_summary(records: list[dict], field: str = "status") -> str:
    counts: dict[str, int] = {}
    for record in records:
        value = record.get(field)
        key = value if isinstance(value, str) and value else "unknown"
        counts[key] = counts.get(key, 0) + 1
    return " ".join(f"{key}={counts[key]}" for key in sorted(counts)) or "0"


def task_dependency_done(task_id: str, by_id: dict[str, dict], seen: set[str] | None = None) -> bool:
    seen = seen or set()
    if task_id in seen:
        return False
    task = by_id.get(task_id)
    if not isinstance(task, dict):
        return False
    if task.get("state") == "done" or task.get("task_status") == "done":
        return True
    successor = task.get("superseded_by")
    return isinstance(successor, str) and task_dependency_done(successor, by_id, seen | {task_id})


def unassigned_reason(task: dict, by_id: dict[str, dict], plans: dict[str, dict]) -> str:
    plan_id = task.get("plan_id")
    plan = plans.get(plan_id) if isinstance(plan_id, str) else None
    if isinstance(plan, dict) and plan.get("status") != "approved":
        return f"plan={plan.get('status', 'unknown')}"
    review = task.get("revision_review")
    if task.get("previous_task_id") and (not isinstance(review, dict) or review.get("status") != "approved"):
        return f"revision-review={review.get('status', 'pending') if isinstance(review, dict) else 'pending'}"
    dependencies = task.get("depends_on", [])
    if isinstance(dependencies, list):
        incomplete = [value for value in dependencies if isinstance(value, str) and not task_dependency_done(value, by_id)]
        if incomplete:
            return "依存待ち=" + ",".join(incomplete)
    return "空きagent待ち"


def format_orchestrator_lines(root: Path | None = None, records: list[dict] | None = None,
                              max_unassigned: int = 4) -> list[str]:
    base = root or state_root()
    records = records if records is not None else task_records(base)
    requirements = state_records("requirements", base)
    plan_records = state_records("plans", base)
    plans = {record.get("plan_id"): record for record in plan_records if isinstance(record.get("plan_id"), str)}
    by_id = {record.get("task_id"): record for record in records if isinstance(record.get("task_id"), str)}
    unfinished = [record for record in records if record.get("state") != "done" and record.get("task_status") != "done"]
    unassigned = [record for record in unfinished if not record.get("agent") and record.get("pipeline_managed") is True]
    assigned = [record for record in unfinished if record.get("agent") and not is_assignment_pending(record)]
    completed = [record for record in records if record.get("state") == "done" or record.get("task_status") == "done"]
    lines = [
        f"  要件 {status_summary(requirements)} | 計画 {status_summary(plan_records)}",
        f"  task 未割当={len(unassigned)} 割当済/実行中={len(assigned)} 完了={len(completed)}",
    ]
    for task in unassigned[:max_unassigned]:
        task_id = short_text(task.get("task_id", "?"), 28)
        summary = task_summary(task, 38)
        reason = short_text(unassigned_reason(task, by_id, plans), 42)
        line = f"  未割当 {task_id} [{short_text(task.get('task_status', '?'), 12)}]"
        if summary:
            line += f" 内容={summary}"
        line += f" 待ち={reason}"
        lines.append(truncate_display(line, shutil.get_terminal_size((120, 24)).columns))
    if len(unassigned) > max_unassigned:
        lines.append(f"  … 他 {len(unassigned) - max_unassigned} 未割当task")
    return lines


def agent_current_tasks(root: Path | None = None, records: list[dict] | None = None) -> dict[str, dict]:
    """Resolve each agent's indexed current task from one state snapshot."""
    base = root or state_root()
    records = records if records is not None else task_records(base)
    by_id = {
        task_id: record
        for record in records
        if isinstance((task_id := record.get("task_id")), str) and task_id
    }
    current: dict[str, dict] = {}
    for path in sorted((base / "agents").glob("*.json")):
        try:
            index = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(index, dict):
            continue
        agent = str(index.get("agent") or path.stem)
        task_id = index.get("current_task_id")
        if not isinstance(task_id, str) or not task_id:
            continue
        record = by_id.get(task_id)
        if record and record.get("state") not in {"done", "stale"}:
            current[agent] = record
    return current


def is_assignment_pending(record: dict) -> bool:
    if record.get("placeholder") is True or record.get("assigned") is False:
        return True
    if str(record.get("assignment") or "").lower() in {"pending", "unassigned"}:
        return True
    return "task assignment pending" in short_text(record.get("goal"), 128).lower()


def task_summary(record: dict, limit: int = 48) -> str:
    for key in ("summary", "current_work", "description", "goal", "next_action", "task_id"):
        value = short_text(record.get(key), limit)
        if value:
            return value
    return ""


def format_task_lines(root: Path | None = None, max_rows: int = 8, records: list[dict] | None = None,
                      include_unassigned: bool = True) -> list[str]:
    records = records if records is not None else task_records(root)
    if not records:
        return ["  現在の作業task未登録（stateなし）"]
    pending = [record for record in records if record.get("state") != "done" and is_assignment_pending(record)]
    active = [record for record in records if record.get("state") != "done" and not is_assignment_pending(record)]
    if not include_unassigned:
        active = [record for record in active if record.get("agent")]
    completed = [record for record in records if record.get("state") == "done" and not is_assignment_pending(record)]
    visible = (active + completed)[:max_rows]
    lines = []
    for record in visible:
        test = record.get("test") or {}
        test_status = short_text((test.get("status") or "") if isinstance(test, dict) else "", 24)
        pr = f"#{record['pr']}" if record.get("pr") else "-"
        raw_task_id = record.get("task_id", "?")
        task_id = short_text(raw_task_id, 32)
        checkpoint = (root or state_root()) / "checkpoints" / f"{raw_task_id}.json"
        checkpoint_info = ""
        try:
            if not isinstance(raw_task_id, str) or not SAFE_ID.fullmatch(raw_task_id):
                raise OSError("invalid task id")
            stat = checkpoint.stat()
            size = stat.st_size
            if size > 512 * 1024:
                checkpoint_info = " checkpoint=large!"
        except OSError:
            pass
        line = (
            f"  {short_text(record.get('agent', '?'), 20)} [{short_text(record.get('phase', '?'), 24)}] "
            f"{task_id} {short_text(record.get('state', '?'), 16)}"
            f"{checkpoint_info}"
        )
        goal = task_summary(record)
        next_action = short_text(record.get("next_action"), 48)
        if goal:
            line += f" 内容={goal}"
        if next_action and next_action != goal:
            line += f" 次={next_action}"
        if pr != "-":
            line += f" PR={pr}"
        if test_status:
            line += f" test={test_status}"
        if record.get("error"):
            line += " ERROR"
        review = record.get("review")
        if isinstance(review, dict) and review.get("status"):
            line += f" review={short_text(review.get('status'), 20)}"
        if record.get("superseded_by"):
            line += f" superseded→{short_text(record.get('superseded_by'), 24)}"
        elif record.get("revision"):
            line += f" revision={short_text(record.get('revision'), 8)}"
        width = shutil.get_terminal_size((120, 24)).columns
        line = truncate_display(line, max(1, width))
        lines.append(line)
    if not visible:
        unassigned_count = len([record for record in records if record.get("state") != "done" and not record.get("agent")])
        if unassigned_count and not include_unassigned:
            return [f"  割当済みtaskなし（未割当 {unassigned_count}件）"]
        return [f"  現在の作業task未登録（agentの割当待ち {len(pending)}件）" if pending else "  現在の作業task未登録"]
    omitted = len(active) + len(completed) - len(visible)
    if omitted:
        lines.append(f"  … 他 {omitted} task")
    return lines
