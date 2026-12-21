#!/usr/bin/env python3
"""Read the PR fields needed by cross-review through GitHub's REST API."""

from __future__ import annotations

import json
import subprocess
import sys


def _api(endpoint: str) -> object:
    result = subprocess.run(
        ["gh", "api", endpoint], capture_output=True, text=True, check=False, timeout=30,
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "gh api failed").strip())
    return json.loads(result.stdout)


def pull_request_metadata(repo: str, number: int) -> dict:
    pr = _api(f"repos/{repo}/pulls/{number}")
    commits = _api(f"repos/{repo}/pulls/{number}/commits?per_page=1")
    if not isinstance(pr, dict):
        raise ValueError("pull request response must be an object")
    if not isinstance(commits, list):
        raise ValueError("pull request commits response must be an array")

    head = pr.get("head") or {}
    base = pr.get("base") or {}
    head_repo = (head.get("repo") or {}).get("full_name")
    base_repo = (base.get("repo") or {}).get("full_name")
    first_commit = commits[0].get("sha", "") if commits else ""
    author = pr.get("user") or {}
    return {
        "number": pr.get("number"),
        "title": pr.get("title", ""),
        "state": str(pr.get("state", "")).upper(),
        "headRefOid": head.get("sha", ""),
        "baseRefName": base.get("ref", ""),
        "headRefName": head.get("ref", ""),
        "body": pr.get("body") or "",
        "labels": pr.get("labels") or [],
        "commits": [{"oid": first_commit}] if first_commit else [],
        "isCrossRepository": not head_repo or not base_repo or head_repo != base_repo,
        "author": {"login": author.get("login", "")},
    }


def main() -> int:
    try:
        if len(sys.argv) != 3 or not sys.argv[2].isdigit():
            raise ValueError("usage: pr_metadata.py <owner/repo> <pr-number>")
        print(json.dumps(pull_request_metadata(sys.argv[1], int(sys.argv[2]))))
        return 0
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"[cross-review] failed to read PR metadata via REST: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
