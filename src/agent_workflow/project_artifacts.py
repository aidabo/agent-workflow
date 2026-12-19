"""Read-only discovery of plan/task metadata in configured workspace projects."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")
PLAN_RE = re.compile(r"^\s*-\s*plan\s*:\s*`?([A-Za-z0-9._-]+)`?(?:\s*\(([^)]*)\))?", re.I)
TASK_RE = re.compile(r"^\s*-\s*task\s*:\s*`?([A-Za-z0-9._-]+)`?(?:\s*\(([^)]*)\))?", re.I)
STATUS_RE = re.compile(r"^\s*-\s*status\s*:\s*(.*?)\s*$", re.I)
MAX_MARKDOWN_BYTES = 1_000_000


def _modified(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(microsecond=0).isoformat()


def _read_metadata(path: Path) -> tuple[dict[str, str], str | None]:
    try:
        if path.is_symlink() or path.stat().st_size > MAX_MARKDOWN_BYTES:
            return {}, "skipped unsafe or oversized Markdown file"
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return {}, "could not read Markdown file"
    result: dict[str, str] = {}
    for line in lines[:40]:
        for key, pattern in (("plan_id", PLAN_RE), ("task_id", TASK_RE)):
            match = pattern.match(line)
            if match:
                result[key] = match.group(1)
                if match.group(2):
                    result[key + "_status"] = match.group(2).strip()
        match = STATUS_RE.match(line)
        if match:
            result["status"] = match.group(1).strip().strip("* ")
    return result, None


def _configured_projects(workspace: Path) -> tuple[dict[str, Any], list[str]]:
    context_file = workspace / "agent-context.json"
    try:
        if context_file.is_symlink():
            return {}, ["agent-context.json is a symlink; project discovery skipped"]
        data = json.loads(context_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, []
    except (OSError, ValueError, UnicodeError):
        return {}, ["agent-context.json could not be read; project discovery skipped"]
    projects = data.get("projects") if isinstance(data, dict) else None
    if projects is None:
        return {}, []
    if not isinstance(projects, dict):
        return {}, ["agent-context.json projects must be an object"]
    return projects, []


def discover_project_artifacts(workspace: Path) -> dict[str, Any]:
    """Return source-linked project artifacts; never creates workflow state."""
    workspace = workspace.resolve()
    projects, warnings = _configured_projects(workspace)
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
        repo = Path(repo_value).expanduser()
        if not repo.is_absolute():
            repo = workspace / repo
        try:
            repo = repo.resolve(strict=True)
            repo.relative_to(workspace)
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
            metadata, warning = _read_metadata(source)
            if warning:
                continue
            if metadata.get("plan_id") and source.name == "plan.md":
                plans.append({
                    "project": name, "repo": config.get("repo"), "plan_id": metadata["plan_id"],
                    "status": metadata.get("plan_id_status") or metadata.get("status") or "unknown",
                    "source_kind": "markdown", "source_path": str(source.relative_to(workspace)),
                    "modified_at": _modified(source),
                })
            task_id = metadata.get("task_id")
            if task_id and SAFE_ID.fullmatch(task_id):
                key = (name, task_id)
                record = tasks_by_project.get(key)
                source_path = str(source.relative_to(workspace))
                if record is None:
                    record = {
                        "project": name, "repo": config.get("repo"), "task_id": task_id,
                        "plan_id": metadata.get("plan_id"), "status": metadata.get("status") or metadata.get("task_id_status") or "unknown",
                        "source_kind": "markdown", "source_path": source_path,
                        "source_paths": [], "modified_at": _modified(source),
                    }
                    tasks_by_project[key] = record
                record["source_paths"].append(source_path)
                record["modified_at"] = max(record["modified_at"], _modified(source))
                if not record.get("plan_id") and metadata.get("plan_id"):
                    record["plan_id"] = metadata["plan_id"]
    for task in tasks_by_project.values():
        task["source_paths"] = sorted(set(task["source_paths"]))
    return {"plans": plans, "tasks": sorted(tasks_by_project.values(), key=lambda item: (item["project"], item["task_id"])),
            "warnings": warnings}
