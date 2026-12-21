#!/usr/bin/env python3
"""Extract the PR author's declared test report without treating it as verified."""
from __future__ import annotations

import json
import re
import sys


SECTION_NAMES = {
    "author test report",
    "author tests",
    "test report",
    "test results",
    "tests",
    "testing",
    "verification",
    "validation",
    "テスト",
    "テスト結果",
    "確認結果",
    "検証",
    "テスト結果（作者申告）",
    "テスト結果 (作者申告)",
    "作者のテスト情報",
}
HEAD_RE = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:head|commit|sha)\s*:\s*`?([0-9a-f]{7,40})`?\s*$")


def extract(body: str, current_head: str) -> dict[str, str]:
    lines = body.splitlines()
    start = next((i for i, line in enumerate(lines)
                  if line.startswith("#") and line.lstrip("# ").strip().casefold() in SECTION_NAMES), None)
    if start is None:
        return {"status": "not-reported", "text": ""}

    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("#")), len(lines))
    section = "\n".join(lines[start + 1:end]).strip()
    if not section:
        return {"status": "not-reported", "text": ""}
    match = HEAD_RE.search(section)
    if not match:
        status = "missing-head"
    else:
        reported_head = match.group(1).lower()
        head = current_head.lower()
        status = "current" if head.startswith(reported_head) or reported_head.startswith(head) else "stale"
    return {"status": status, "text": section[:4000]}


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: author_tests.py <current-head>", file=sys.stderr)
        return 64
    print(json.dumps(extract(sys.stdin.read(), sys.argv[1]), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
