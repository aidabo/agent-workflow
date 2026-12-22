#!/usr/bin/env python3
"""Post a cross-review report using GitHub's REST issue-comment endpoint."""

from __future__ import annotations

import json
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from gh_api_guard import run_gh


def post_comment(repo: str, pr: int, body: str, *, retry: bool = False) -> None:
    marker = hashlib.sha256(body.encode("utf-8")).hexdigest()
    marker_text = f"<!-- agent-workflow-cross-review:{marker} -->"
    comment_body = f"{body.rstrip()}\n\n{marker_text}"
    if retry:
        result = run_gh(
            ["gh", "api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr}/comments?per_page=100"],
            capture_output=True, text=True, check=False,
            timeout=float(os.environ.get("CR_GH_TIMEOUT", "12")),
        )
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout or "GitHub comment lookup failed").strip())
        try:
            pages = json.loads(result.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise RuntimeError("GitHub comment lookup returned invalid JSON") from exc
        if any(marker_text in comment.get("body", "")
               for page in pages if isinstance(page, list)
               for comment in page if isinstance(comment, dict)):
            return
    result = run_gh(
        ["gh", "api", "-X", "POST", f"repos/{repo}/issues/{pr}/comments", "--input", "-"],
        input=json.dumps({"body": comment_body}), capture_output=True, text=True, check=False,
        timeout=float(os.environ.get("CR_GH_TIMEOUT", "12")),
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "GitHub comment failed").strip())


def main() -> int:
    if len(sys.argv) not in (4, 5) or not sys.argv[2].isdigit() or (len(sys.argv) == 5 and sys.argv[4] != "--retry"):
        print("usage: post_comment.py <owner/repo> <pr-number> <markdown-file> [--retry]", file=sys.stderr)
        return 2
    try:
        args = (sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]).read_text(encoding="utf-8"))
        if len(sys.argv) == 5:
            post_comment(*args, retry=True)
        else:
            post_comment(*args)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"[cross-review] REST comment failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
