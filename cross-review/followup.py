#!/usr/bin/env python3
"""Create one workflow task for a reviewed PR when continuation is enabled."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.status import (  # noqa: E402
    assignment_lock,
    atomic_write,
    now,
    path_for,
    read_object,
    safe_id,
    state_root,
)
from agent_workflow.workflow_config import load_workflow_config  # noqa: E402
from status import summarize_report  # noqa: E402


SAFE_BRANCH = re.compile(r"[^A-Za-z0-9._-]+")


def find_workspace(report_dir: Path, source_worktree: Path) -> Path:
    candidates = [report_dir, *report_dir.parents, source_worktree, *source_worktree.parents]
    for candidate in candidates:
        if (candidate / ".agent-workflow" / "state" / "tasks").is_dir():
            return candidate
    return source_worktree


def report_has_proposals(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    section = text.split("## 提案", 1)[1] if "## 提案" in text else ""
    return bool(section and re.search(r"^- \[(補足|改善|魅力)\]", section, re.MULTILINE))


def review_evidence(report_dir: Path, review_state_dir: Path, repo: str, pr: int, head_short: str, mode: str, reviewers: list[str]) -> dict[str, Any]:
    if reviewers:
        reports = [report_dir / f"{repo}-pr{pr}-{head_short}-{reviewer}.md" for reviewer in reviewers]
        missing = [
            reviewer for reviewer, path in zip(reviewers, reports)
            if not path.is_file() or not (review_state_dir / f"{repo}-{pr}-{head_short}-{reviewer}.done").is_file()
        ]
    else:
        reports = sorted(report_dir.glob(f"{repo}-pr{pr}-{head_short}-*.md"))
        missing = []
    reports = [path for path in reports if not path.name.endswith("-limit.md")]
    if missing:
        return {"reports": [str(path) for path in reports if path.is_file()], "evidence": [], "pending_reviewers": missing}
    evidence = []
    for path in reports:
        summary = summarize_report(path)
        blocking = (
            summary["verdict"] == "CHANGES_REQUESTED"
            or summary.get("tests_failed")
            or summary.get("secrets")
            or any(summary.get("sev", {}).get(level, 0) for level in ("高", "中"))
        )
        actionable = blocking or (mode == "all" and report_has_proposals(path))
        if actionable:
            evidence.append({
                "reviewer": summary.get("author") or path.stem.rsplit("-", 1)[-1],
                "report": str(path),
                "verdict": summary.get("verdict"),
                "severity": summary.get("sev", {}),
                "tests_failed": bool(summary.get("tests_failed")),
                "secrets": bool(summary.get("secrets")),
                "blocking": blocking,
            })
    return {"reports": [str(path) for path in reports], "evidence": evidence}


def task_matches(task: dict[str, Any], repo: str, github_repo: str, pr: int) -> bool:
    return task.get("pr") == pr and task.get("repo") in {repo, github_repo}


def find_source_task(root: Path, repo: str, github_repo: str, pr: int) -> tuple[dict[str, Any] | None, str | None]:
    matches = []
    for path in sorted((root / "tasks").glob("*.json")):
        try:
            task = read_object(path, "task")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if task_matches(task, repo, github_repo, pr):
            matches.append(task)
    if not matches:
        return None, "source task with matching PR was not found"
    if len(matches) > 1:
        return None, "multiple source tasks match the same repository and PR"
    return matches[0], None


def prepare_worktree(source_dir: Path, branch: str, head: str, task_id: str) -> Path:
    """Create an isolated branch/worktree at the immutable reviewed head."""
    if not (source_dir / ".git").exists() and not (source_dir / ".git").is_file():
        raise ValueError(f"source repo is not a git worktree: {source_dir}")
    target = source_dir.parent / f"{source_dir.name}-{task_id}"
    if target.exists():
        actual = subprocess.check_output(["git", "-C", str(target), "rev-parse", "HEAD"], text=True).strip()
        if actual != head:
            raise ValueError(f"follow-up worktree exists at a different head: {target}")
        return target
    branch_result = subprocess.run(
        ["git", "-C", str(source_dir), "rev-parse", "--verify", branch],
        capture_output=True, text=True, check=False,
    )
    if branch_result.returncode == 0:
        branch_head = branch_result.stdout.strip()
        if branch_head != head:
            raise ValueError(f"follow-up branch already exists at a different head: {branch}")
        subprocess.run(["git", "-C", str(source_dir), "worktree", "add", str(target), branch], check=True)
    else:
        subprocess.run(["git", "-C", str(source_dir), "worktree", "add", "-b", branch, str(target), head], check=True)
    return target


def create_followup(args: argparse.Namespace) -> dict[str, Any]:
    config_path = Path(args.config).expanduser().resolve() if args.config else find_workspace(
        Path(args.report_dir).resolve(), Path(args.source_worktree).resolve()
    ) / "workflow.yaml"
    config = load_workflow_config(config_path)
    if not config.get("continue_after_review") or config.get("review_followup_mode") == "none":
        return {"created": False, "reason": "continuation disabled"}

    mode = config["review_followup_mode"]
    evidence = review_evidence(Path(args.report_dir).resolve(), Path(args.review_state_dir).resolve(), args.repo, args.pr, args.head_short, mode, args.reviewers)
    if not evidence["evidence"]:
        reason = "reviews pending" if evidence.get("pending_reviewers") else "no actionable review findings"
        return {"created": False, "reason": reason, **evidence}

    workspace = find_workspace(Path(args.report_dir).resolve(), Path(args.source_worktree).resolve())
    root = state_root(workspace, args.state_root)
    source, source_error = find_source_task(root, args.repo, args.github_repo, args.pr)
    if source is None:
        return {"created": False, "reason": source_error, **evidence}
    plan_id = source.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id:
        return {"created": False, "reason": "source task has no plan", "source_task": source.get("task_id"), **evidence}

    event_id = safe_id(f"{args.repo}-{args.pr}-{args.head_short}", "review event")
    event_path = root / "review-followups" / f"{event_id}.json"
    task_id = safe_id(f"review-next-{args.repo}-{args.pr}-{args.head_short}", "task_id")
    with assignment_lock(root):
        task_path = path_for(root, "tasks", task_id)
        # An existing task is authoritative; only repair the missing event and never recreate its worktree.
        if task_path.exists():
            if not event_path.is_file():
                atomic_write(event_path, {"event": "review_followup_created", "task_id": task_id, "pr": args.pr, "head": args.head, "created_at": now(), "recovered": True})
            return {"created": False, "reason": "already created", "task_id": task_id, **evidence}
        plan_path = path_for(root, "plans", plan_id)
        plan = read_object(plan_path, "plan")
        if plan.get("status") != "approved":
            return {"created": False, "reason": "source plan is not approved", "plan_id": plan_id, **evidence}
        branch = SAFE_BRANCH.sub("-", f"review-{args.repo}-pr-{args.pr}-{args.head_short}").strip("-")
        followup_dir = prepare_worktree(Path(source["repo_dir"]).resolve(), branch, args.head, task_id)
        timestamp = now()
        task = {
            "task_id": task_id,
            "plan_id": plan_id,
            "agent": None,
            "summary": f"レビュー指摘対応 PR #{args.pr}",
            "goal": "レビュー済み HEAD を基準に、指摘を解消して follow-up PR を作成する",
            "next_action": "レビュー report を確認し、reviewed HEAD から専用 branch を作成して指摘を修正する",
            "repo": args.github_repo,
            "repo_dir": str(followup_dir),
            "branch": branch,
            "base_branch": source.get("branch"),
            "base_head": args.head,
            "source_repo_dir": source.get("repo_dir"),
            "purpose_key": source.get("purpose_key") or plan_id,
            "acceptance_criteria": [
                "レビュー report の対象指摘を解消する",
                "reviewed HEAD を上書きせず別 branch／PR で検証する",
            ],
            "depends_on": [],
            "phase": "docs",
            "state": "idle",
            "task_status": "ready",
            "pipeline_managed": True,
            "review_followup": {"pr": args.pr, "head": args.head, "mode": mode, **evidence},
            "created_at": timestamp,
            "updated_at": timestamp,
        }
        atomic_write(task_path, task)
        task_ids = plan.get("task_ids") if isinstance(plan.get("task_ids"), list) else []
        if task_id not in task_ids:
            plan["task_ids"] = [*task_ids, task_id]
            plan["updated_at"] = timestamp
            atomic_write(plan_path, plan)
        atomic_write(event_path, {"event": "review_followup_created", "task_id": task_id, "pr": args.pr, "head": args.head, "created_at": timestamp})
    return {"created": True, "task_id": task_id, "branch": branch, "repo_dir": str(followup_dir), **evidence}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--github-repo", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--head-short", required=True)
    parser.add_argument("--report-dir", required=True)
    parser.add_argument("--review-state-dir", required=True)
    parser.add_argument("--source-worktree", required=True)
    parser.add_argument("--state-root")
    parser.add_argument("--config")
    parser.add_argument("--reviewer", action="append", dest="reviewers", default=[])
    args = parser.parse_args()
    print(json.dumps(create_followup(args), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
