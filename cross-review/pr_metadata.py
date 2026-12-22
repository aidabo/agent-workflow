#!/usr/bin/env python3
"""Read the PR fields needed by cross-review through GitHub's REST API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

from gh_api_guard import cooldown_remaining, run_gh


def _api(endpoint: str, *, paginate: bool = False) -> Any:
    command = ["gh", "api"]
    if paginate:
        command.extend(["--paginate", "--slurp"])
    command.append(endpoint)
    result = run_gh(
        command, capture_output=True, text=True, check=False,
        timeout=float(os.environ.get("CR_GH_TIMEOUT", "12")),
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "gh api failed").strip())
    return json.loads(result.stdout)


def normalize_pull_request(pr: dict) -> dict:
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    head_repo = (head.get("repo") or {}).get("full_name")
    base_repo = (base.get("repo") or {}).get("full_name")
    author = pr.get("user") or {}
    merged_at = pr.get("merged_at")
    state = "MERGED" if merged_at else str(pr.get("state", "")).upper()
    return {
        "number": pr.get("number"),
        "title": pr.get("title", ""),
        "state": state,
        "headRefOid": head.get("sha", ""),
        "baseRefName": base.get("ref", ""),
        "headRefName": head.get("ref", ""),
        "body": pr.get("body") or "",
        "labels": pr.get("labels") or [],
        "commitCount": int(pr.get("commits") or 0),
        "isCrossRepository": not head_repo or not base_repo or head_repo != base_repo,
        "isDraft": bool(pr.get("draft", False)),
        "author": {"login": author.get("login", "")},
        "updatedAt": pr.get("updated_at"),
        "mergedAt": merged_at,
        "closedAt": pr.get("closed_at"),
        "url": pr.get("html_url"),
    }


def pull_request_metadata(repo: str, number: int) -> dict:
    pr = _api(f"repos/{repo}/pulls/{number}")
    if not isinstance(pr, dict):
        raise ValueError("pull request response must be an object")
    return normalize_pull_request(pr)


def list_pull_requests(repo: str, state: str = "open", *, limit: int | None = None) -> list[dict]:
    """List PRs through REST, following pagination without GraphQL."""
    per_page = 100 if limit is None else min(max(int(limit), 1), 100)
    response = _api(f"repos/{repo}/pulls?state={state}&per_page={per_page}", paginate=limit is None)
    if not isinstance(response, list):
        raise ValueError("pull request list response must be an array")
    pages = response if limit is None else [response]
    prs = [pr for page in pages if isinstance(page, list) for pr in page if isinstance(pr, dict)]
    # gh --paginate --slurp emits one array of pages; accept a direct array too
    # for mocked callers and older gh versions.
    if not prs and pages and all(isinstance(item, dict) for item in pages):
        prs = pages
    normalized = [normalize_pull_request(pr) for pr in prs]
    return normalized[:limit] if limit is not None else normalized


def pull_requests_for_head(repo: str, branch: str) -> list[dict]:
    owner, _, _name = repo.partition("/")
    if not owner or not branch:
        raise ValueError("repository and branch are required")
    from urllib.parse import quote
    head = quote(f"{owner}:{branch}", safe=":")
    prs = _api(f"repos/{repo}/pulls?state=all&head={head}&per_page=100")
    if not isinstance(prs, list):
        raise ValueError("pull request head search response must be an array")
    return [normalize_pull_request(pr) for pr in prs if isinstance(pr, dict)]


def first_commit_oid(repo: str, number: int) -> str:
    commits = _api(f"repos/{repo}/pulls/{number}/commits?per_page=1")
    if not isinstance(commits, list):
        raise ValueError("pull request commits response must be an array")
    return str(commits[0].get("sha") or "") if commits and isinstance(commits[0], dict) else ""


def main() -> int:
    try:
        if len(sys.argv) == 2 and sys.argv[1] == "--cooldown-remaining":
            print(cooldown_remaining())
            return 0
        empty_is_no_output = False
        output_as_text = False
        if len(sys.argv) == 3 and sys.argv[2].isdigit():
            value = pull_request_metadata(sys.argv[1], int(sys.argv[2]))
        elif len(sys.argv) == 4 and sys.argv[1] == "--list" and sys.argv[3] in {"open", "closed", "all"}:
            value = list_pull_requests(sys.argv[2], sys.argv[3])
        elif len(sys.argv) == 4 and sys.argv[1] == "--find-head":
            value = pull_requests_for_head(sys.argv[2], sys.argv[3])
        elif len(sys.argv) == 4 and sys.argv[1] == "--find-head-one":
            matches = pull_requests_for_head(sys.argv[2], sys.argv[3])
            value = matches[0] if matches else None
            empty_is_no_output = True
        elif len(sys.argv) == 4 and sys.argv[1] == "--first-commit" and sys.argv[3].isdigit():
            value = first_commit_oid(sys.argv[2], int(sys.argv[3]))
            output_as_text = True
        else:
            raise ValueError("usage: pr_metadata.py <owner/repo> <pr-number> (normalized JSON) | --list <owner/repo> <open|closed|all> (JSON array) | --find-head <owner/repo> <branch> (JSON array) | --find-head-one <owner/repo> <branch> (JSON object or no output) | --first-commit <owner/repo> <pr-number> (plain SHA or no output)")
        if not (empty_is_no_output and value is None):
            print(value if output_as_text else json.dumps(value))
        return 0
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        print(f"[cross-review] failed to read PR metadata via REST: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
