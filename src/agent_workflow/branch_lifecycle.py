"""Safe inspection and cleanup for completed agent branch/worktree series."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_git(cwd: Path, *args: str) -> tuple[int, str]:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return result.returncode, result.stdout.strip()


def read_tasks(state_root: Path) -> list[dict[str, Any]]:
    tasks = []
    for path in sorted((state_root / "tasks").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if isinstance(record, dict):
            tasks.append(record)
    return tasks


def worktrees(repo_dir: Path) -> list[dict[str, str]]:
    code, output = run_git(repo_dir, "worktree", "list", "--porcelain")
    if code != 0:
        return []
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in output.splitlines() + [""]:
        if not line:
            if current:
                records.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    return records


def inspect_groups(state_root: Path, workspace: Path | None = None) -> list[dict[str, Any]]:
    workspace = workspace.expanduser().resolve() if workspace else None
    groups: dict[str, list[dict[str, Any]]] = {}
    all_tasks = read_tasks(state_root)
    tasks_by_id = {task.get("task_id"): task for task in all_tasks if isinstance(task.get("task_id"), str)}

    def effectively_done(task: dict[str, Any], seen: set[str] | None = None) -> bool:
        if task.get("state") == "done" or task.get("task_status") == "done":
            return True
        successor_id = task.get("superseded_by")
        if not isinstance(successor_id, str):
            return False
        seen = seen or set()
        if successor_id in seen:
            return False
        successor = tasks_by_id.get(successor_id)
        return isinstance(successor, dict) and effectively_done(successor, seen | {successor_id})

    for task in all_tasks:
        if task.get("task_kind") == "video":       # no branch to clean up
            continue
        key = task.get("purpose_key") or task.get("plan_id") or task.get("task_id")
        if isinstance(key, str):
            groups.setdefault(key, []).append(task)
    active_context_users: dict[tuple[str, str], list[str]] = {}
    for task in all_tasks:
        if effectively_done(task) or not task.get("repo_dir") or not task.get("branch"):
            continue
        context_key = (str(Path(str(task["repo_dir"])).expanduser().resolve()), str(task["branch"]))
        active_context_users.setdefault(context_key, []).append(str(task.get("task_id") or "unknown"))
    results = []
    for purpose_key, tasks in sorted(groups.items()):
        active = [task.get("task_id") for task in tasks if not effectively_done(task)]
        contexts = {
            (task.get("repo_dir"), task.get("branch"))
            for task in tasks
            if task.get("repo_dir") and task.get("branch")
        }
        item: dict[str, Any] = {"purpose_key": purpose_key, "task_ids": [task.get("task_id") for task in tasks]}
        if active:
            item["status"] = "blocked"
            item["reason"] = "active tasks remain"
            item["active_task_ids"] = active
            results.append(item)
            continue
        if len(contexts) != 1:
            item["status"] = "blocked"
            item["reason"] = "missing or ambiguous repo_dir/branch context"
            item["contexts"] = [list(context) for context in sorted(contexts)]
            results.append(item)
            continue
        repo_dir_value, branch = next(iter(contexts))
        repo_dir = Path(str(repo_dir_value)).expanduser().resolve()
        item.update({"repo_dir": str(repo_dir), "branch": branch})
        outside_users = [task_id for task_id in active_context_users.get((str(repo_dir), str(branch)), []) if task_id not in item["task_ids"]]
        if outside_users:
            item.update({"status": "blocked", "reason": "worktree is used by active tasks", "active_task_ids": outside_users})
            results.append(item)
            continue
        if workspace is not None and workspace not in repo_dir.parents and repo_dir != workspace:
            item.update({"status": "blocked", "reason": "repo_dir is outside workspace"})
            results.append(item)
            continue
        code, top = run_git(repo_dir, "rev-parse", "--show-toplevel")
        code_common, common = run_git(repo_dir, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if code != 0 or code_common != 0:
            item.update({"status": "blocked", "reason": "repo_dir is not a git worktree"})
            results.append(item)
            continue
        repo_root = Path(common).resolve().parent
        code, dirty = run_git(repo_dir, "status", "--porcelain")
        if code != 0 or dirty:
            item.update({"status": "blocked", "reason": "worktree has uncommitted changes"})
            results.append(item)
            continue
        listed = worktrees(repo_root)
        target = next((record for record in listed if record.get("worktree") == str(repo_dir)), None)
        if target is None:
            item.update({"status": "blocked", "reason": "repo_dir is not a registered worktree"})
            results.append(item)
            continue
        if target.get("branch") != f"refs/heads/{branch}":
            item.update({"status": "blocked", "reason": "registered worktree branch differs from task branch"})
            results.append(item)
            continue
        branch_ref = f"refs/heads/{branch}"
        code, _ = run_git(repo_root, "show-ref", "--verify", "--quiet", branch_ref)
        if code != 0:
            item.update({"status": "blocked", "reason": "local branch no longer exists"})
            results.append(item)
            continue
        code, merged = run_git(repo_root, "branch", "--merged")
        is_merged = code == 0 and any(line.strip().lstrip("*+").strip() == branch for line in merged.splitlines())
        item["merged"] = is_merged
        if not is_merged:
            item.update({"status": "blocked", "reason": "branch is not merged into current base"})
        elif repo_dir == repo_root:
            item.update({"status": "candidate", "reason": "main worktree retained; local branch can be reviewed"})
        else:
            item.update({"status": "candidate", "reason": "completed clean merged worktree"})
        results.append(item)
    return results


def apply_candidates(candidates: list[dict[str, Any]], state_root: Path | None = None,
                     workspace: Path | None = None) -> list[dict[str, Any]]:
    if state_root is not None:
        candidates = inspect_groups(state_root, workspace)
    applied = []
    for item in candidates:
        if item.get("status") != "candidate" or item.get("reason", "").startswith("main worktree"):
            continue
        repo_dir = Path(item["repo_dir"])
        code, common = run_git(repo_dir, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if code != 0:
            item["status"] = "blocked"
            item["reason"] = "cannot resolve git common directory"
            continue
        repo_root = Path(common).resolve().parent
        code, dirty = run_git(repo_dir, "status", "--porcelain")
        listed = worktrees(repo_root)
        target = next((record for record in listed if record.get("worktree") == str(repo_dir)), None)
        if code != 0 or dirty or target is None or target.get("branch") != f"refs/heads/{item['branch']}":
            item["status"] = "blocked"
            item["reason"] = "worktree changed after inspection"
            continue
        code, message = run_git(repo_root, "worktree", "remove", str(repo_dir))
        if code != 0:
            item["status"] = "blocked"
            item["reason"] = f"worktree removal failed: {message or 'unknown error'}"
            continue
        code, message = run_git(repo_root, "branch", "-d", item["branch"])
        if code != 0:
            item["status"] = "blocked"
            item["reason"] = f"branch removal failed: {message or 'unknown error'}"
            continue
        applied.append({"purpose_key": item["purpose_key"], "repo_dir": str(repo_dir), "branch": item["branch"]})
    return applied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-branch-cleanup")
    parser.add_argument("--state-root", required=True)
    parser.add_argument("--workspace")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    candidates = inspect_groups(
        Path(args.state_root).expanduser().resolve(),
        Path(args.workspace).expanduser().resolve() if args.workspace else None,
    )
    applied = apply_candidates(candidates, Path(args.state_root).expanduser().resolve(), Path(args.workspace).expanduser().resolve() if args.workspace else None) if args.apply else []
    print(json.dumps({"dry_run": not args.apply, "candidates": candidates, "applied": applied}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
