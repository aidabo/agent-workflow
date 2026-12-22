#!/usr/bin/env python3
"""Post a cross-review report using GitHub's REST issue-comment endpoint."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from gh_api_guard import run_gh


def post_comment(repo: str, pr: int, body: str) -> None:
    result = run_gh(
        ["gh", "api", "-X", "POST", f"repos/{repo}/issues/{pr}/comments", "--input", "-"],
        input=json.dumps({"body": body}), capture_output=True, text=True, check=False,
        timeout=float(os.environ.get("CR_GH_TIMEOUT", "12")),
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "GitHub comment failed").strip())


def main() -> int:
    if len(sys.argv) != 4 or not sys.argv[2].isdigit():
        print("usage: post_comment.py <owner/repo> <pr-number> <markdown-file>", file=sys.stderr)
        return 2
    try:
        post_comment(sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]).read_text(encoding="utf-8"))
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"[cross-review] REST comment failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
