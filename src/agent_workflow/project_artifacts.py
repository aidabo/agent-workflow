"""Read-only discovery of plan/task metadata in configured workspace projects."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .context import check_path, context_projects, expand_path
from .task_lifecycle import LIFECYCLE_STATUSES

SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")
PLAN_RE = re.compile(r"^\s*-\s*plan\s*:\s*`?([A-Za-z0-9._-]+)`?(?:\s*\(([^)]*)\))?\s*$", re.I)
TASK_RE = re.compile(r"^\s*-\s*task\s*:\s*`?([A-Za-z0-9._-]+)`?(?:\s*\(([^)]*)\))?\s*$", re.I)
STATUS_RE = re.compile(r"^\s*-\s*status\s*:\s*(.*?)\s*$", re.I)
LIFECYCLE_RE = re.compile(r"^\s*-\s*(?:lifecycle(?:_status)?|tracking(?:_status)?)\s*:\s*(.*?)\s*$", re.I)
NEXT_ACTION_RE = re.compile(r"^\s*-\s*next[_ ]action\s*:\s*(.*?)\s*$", re.I)
TITLE_RE = re.compile(r"^\s*#\s+(.+?)\s*$")
MAX_MARKDOWN_BYTES = 1_000_000
PLAN_INLINE_RE = re.compile(r"(?:^|\s)(?:plan|plan_id)\s*:\s*\x60?([A-Za-z0-9._-]+)\x60?", re.I)
OWNER_TASK_RE = re.compile(r"\|\s*([A-Za-z0-9._-]+)\s*\|\s*G(?:-pre|\d+)\b", re.I)


def _modified(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(microsecond=0).isoformat()
    except OSError:
        return None


def _read_metadata(path: Path, *, allow_matrix_metadata: bool = False) -> tuple[dict[str, str], str | None]:
    try:
        if path.is_symlink() or path.stat().st_size > MAX_MARKDOWN_BYTES:
            return {}, "skipped unsafe or oversized Markdown file"
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return {}, "could not read Markdown file"
    result: dict[str, str] = {}
    task_ids: list[str] = []
    fence_marker: str | None = None
    for line in lines[:40]:
        fence = re.match(r"^\s*(```+|~~~+)", line)
        if fence:
            marker = fence.group(1)[0]
            fence_marker = None if fence_marker == marker else marker if fence_marker is None else fence_marker
            continue
        if fence_marker:
            continue
        if "title" not in result:
            title_match = TITLE_RE.match(line)
            if title_match:
                result["title"] = title_match.group(1).strip()
        for key, pattern in (("plan_id", PLAN_RE), ("task_id", TASK_RE)):
            match = pattern.match(line)
            if match:
                result[key] = match.group(1)
                if key == "task_id":
                    task_ids.append(match.group(1))
                if match.group(2):
                    result[key + "_status"] = match.group(2).strip()
        if allow_matrix_metadata:
            inline_plan = PLAN_INLINE_RE.search(line)
            if inline_plan and "plan_id" not in result:
                result["plan_id"] = inline_plan.group(1).rstrip(".")
            owner_task = OWNER_TASK_RE.search(line)
            if owner_task:
                task_ids.append(owner_task.group(1))
        match = STATUS_RE.match(line)
        if match:
            result["status"] = match.group(1).strip().strip("* ")
        match = LIFECYCLE_RE.match(line)
        if match:
            result["lifecycle_status"] = match.group(1).strip().strip("* ").lower()
        match = NEXT_ACTION_RE.match(line)
        if match:
            result["next_action"] = match.group(1).strip().strip("* ")
    if task_ids:
        result["task_ids"] = ",".join(dict.fromkeys(task_ids))
    return result, None


def _source_path(path: Path, workspace: Path) -> str:
    try:
        return str(path.relative_to(workspace))
    except ValueError:
        return str(path)


def _configured_projects(workspace: Path) -> tuple[dict[str, Any], list[str], Path, bool]:
    context_file = workspace / "agent-context.json"
    try:
        if context_file.is_symlink():
            return {}, ["agent-context.json is a symlink; project discovery skipped"], workspace, False
        data = json.loads(context_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, [], workspace, False
    except (OSError, ValueError, UnicodeError):
        return {}, ["agent-context.json could not be read; project discovery skipped"], workspace, False
    try:
        projects = context_projects(data)
        workspace_value = data.get("workspace_root")
        if not isinstance(workspace_value, str) or not workspace_value:
            raise ValueError("context config requires workspace_root")
        configured_root = expand_path(workspace_value, context_file.parent)
        allow_external = data.get("allow_external_nonsecret") is True
    except (AttributeError, ValueError, TypeError):
        return {}, ["agent-context.json project configuration is invalid"], workspace, False
    return projects, [], configured_root, allow_external


def discover_project_artifacts(workspace: Path) -> dict[str, Any]:
    """Return source-linked project artifacts; never creates workflow state."""
    workspace = workspace.resolve()
    projects, warnings, configured_root, allow_external = _configured_projects(workspace)
    plans: list[dict[str, Any]] = []
    tasks_by_project: dict[tuple[str, str], dict[str, Any]] = {}
    for name, config in sorted(projects.items()):
        if not isinstance(name, str) or not isinstance(config, dict):
            warnings.append("ignored invalid project registration")
            continue
        repo_value = config.get("repo_dir")
        if not isinstance(repo_value, str) or not repo_value.strip():
            warnings.append(f"{name}: repo_dir is missing")
            continue
        try:
            repo = expand_path(repo_value, configured_root).resolve(strict=True)
            check_path(repo, configured_root, allow_external=allow_external)
        except (OSError, ValueError):
            warnings.append(f"{name}: repo_dir is unavailable or outside workspace")
            continue
        if not repo.is_dir():
            continue
        docs = repo / "docs"
        if not docs.is_dir() or docs.is_symlink():
            continue
        markdown = sorted(docs.rglob("*.md"))
        for source in markdown:
            try:
                source.resolve(strict=True).relative_to(repo)
            except (OSError, ValueError):
                warnings.append(f"{name}: ignored Markdown path outside repository")
                continue
            metadata, warning = _read_metadata(source, allow_matrix_metadata=source.name == "verification-matrix.md")
            if warning:
                warnings.append(f"{name}: {source.name}: {warning}")
                continue
            modified_at = _modified(source)
            if modified_at is None:
                continue
            if metadata.get("plan_id") and source.name in {"plan.md", "verification-matrix.md"}:
                plans.append({
                    "project": name, "repo": config.get("repo"), "repo_dir": str(repo), "plan_id": metadata["plan_id"],
                    "title": metadata.get("title") or metadata["plan_id"],
                    "status": metadata.get("plan_id_status") or metadata.get("status") or "unknown",
                    "source_kind": "markdown", "source_path": _source_path(source, workspace),
                    "modified_at": modified_at,
                })
            metadata_task_ids = [
                item for item in str(metadata.get("task_ids") or metadata.get("task_id") or "").split(",")
                if SAFE_ID.fullmatch(item)
            ]
            for task_id in metadata_task_ids:
                key = (name, task_id)
                record = tasks_by_project.get(key)
                source_path = _source_path(source, workspace)
                if record is None:
                    record = {
                        "project": name, "repo": config.get("repo"), "repo_dir": str(repo), "task_id": task_id,
                        "title": metadata.get("title") or task_id,
                        "plan_id": metadata.get("plan_id"), "status": metadata.get("status") or metadata.get("task_id_status") or "unknown",
                        "source_kind": "markdown", "source_path": source_path,
                        "source_paths": [], "modified_at": modified_at,
                        "_status_explicit": bool(metadata.get("status")),
                        "_status_modified_at": modified_at if metadata.get("status") else "",
                        "lifecycle_status": metadata.get("lifecycle_status"),
                        "next_action": metadata.get("next_action"),
                    }
                    tasks_by_project[key] = record
                elif metadata.get("status"):
                    if record.get("_status_explicit") and record.get("status") != metadata["status"]:
                        warnings.append(f"{name}: conflicting status metadata for task {task_id}")
                    if not record.get("_status_explicit") or modified_at >= record.get("_status_modified_at", ""):
                        record["status"] = metadata["status"]
                        record["_status_explicit"] = True
                        record["_status_modified_at"] = modified_at
                record["source_paths"].append(source_path)
                record["modified_at"] = max(record["modified_at"], modified_at)
                if not record.get("plan_id") and metadata.get("plan_id"):
                    record["plan_id"] = metadata["plan_id"]
                if metadata.get("lifecycle_status"):
                    record["lifecycle_status"] = metadata["lifecycle_status"]
                if metadata.get("next_action"):
                    record["next_action"] = metadata["next_action"]
    for task in tasks_by_project.values():
        task.pop("_status_explicit", None)
        task.pop("_status_modified_at", None)
        task["source_paths"] = sorted(set(task["source_paths"]))
        lifecycle = task.get("lifecycle_status")
        next_action = task.get("next_action")
        task["tracking_complete"] = lifecycle in LIFECYCLE_STATUSES and isinstance(next_action, str) and bool(next_action.strip())
        matrix_source = any(path.endswith("/verification-matrix.md") for path in task["source_paths"])
        if not task["tracking_complete"]:
            task["lifecycle_status"] = "paused"
            task["next_action"] = "source docsにlifecycle_statusとnext_actionを記録して継続判断する"
        if (lifecycle is not None or next_action is not None or matrix_source) and not task["tracking_complete"]:
            warnings.append(
                f"{task['project']}: task {task['task_id']} requires lifecycle_status "
                "(continue/paused/blocked/cancelled/done) and next_action"
            )
    unique_plans: dict[tuple[str, str], dict[str, Any]] = {}
    for plan in plans:
        key = (str(plan.get("project")), str(plan.get("plan_id")))
        previous = unique_plans.get(key)
        if previous is None or (
            str(plan.get("source_path", "")).endswith("/plan.md")
            and not str(previous.get("source_path", "")).endswith("/plan.md")
        ):
            unique_plans[key] = plan
    return {"plans": list(unique_plans.values()), "tasks": sorted(tasks_by_project.values(), key=lambda item: (item["project"], item["task_id"])),
            "warnings": warnings}
