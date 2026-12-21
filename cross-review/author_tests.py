#!/usr/bin/env python3
"""Extract the PR author's declared test report without treating it as verified."""
from __future__ import annotations

import json
import re
import sys


CANONICAL_NAMES = {
    "author test report",
    "author tests",
    "テスト結果（作者申告）",
    "テスト結果 (作者申告)",
    "作者のテスト情報",
}
LEGACY_NAMES = {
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
}
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
HEAD_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?(?:head|commit|sha)(?:\*\*)?\s*:\s*`?([0-9a-f]{7,40})`?(?=\s|$)"
)
MAX_TEXT = 4000


def sections(body: str) -> list[tuple[str, int, str]]:
    found: list[tuple[str, int, str]] = []
    active_name = ""
    active_level = 0
    content: list[str] = []
    fence_char = ""
    fence_length = 0

    for line in body.splitlines():
        fence = FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)
            char, length = marker[0], len(marker)
            if not fence_char:
                fence_char, fence_length = char, length
            elif char == fence_char and length >= fence_length and not fence.group(2).strip():
                fence_char, fence_length = "", 0
            if active_name:
                content.append(line)
            continue

        heading = None if fence_char else HEADING_RE.match(line)
        if heading:
            level, name = len(heading.group(1)), heading.group(2).strip().casefold()
            if active_name and level <= active_level:
                found.append((active_name, active_level, "\n".join(content).strip()))
                active_name, content = "", []
            if not active_name:
                active_name, active_level = name, level
                content = []
            else:
                content.append(line)
            continue
        if active_name:
            content.append(line)

    if active_name:
        found.append((active_name, active_level, "\n".join(content).strip()))
    return found


def extract(body: str, current_head: str) -> dict[str, str]:
    candidates = sections(body)
    canonical = [section for section in candidates if section[0] in CANONICAL_NAMES]
    legacy = [section for section in candidates if section[0] in LEGACY_NAMES]
    choices = canonical or legacy
    if not choices:
        return {"status": "not-reported", "text": ""}

    def matches_current_head(text: str) -> bool:
        match = HEAD_RE.search(text)
        head = (current_head or "").lower()
        if not match or not re.fullmatch(r"[0-9a-f]{7,40}", head):
            return False
        reported = match.group(1).lower()
        return head.startswith(reported) or reported.startswith(head)

    # Prefer a report for the current head, then a report with any declared head.
    section = next((text for _name, _level, text in choices if matches_current_head(text)), None)
    if section is None:
        section = next((text for _name, _level, text in choices if HEAD_RE.search(text)), choices[0][2])
    if not section:
        return {"status": "not-reported", "text": ""}
    match = HEAD_RE.search(section)
    if not match:
        status = "missing-head"
    elif not re.fullmatch(r"[0-9a-fA-F]{7,40}", current_head or ""):
        status = "missing-current-head"
    else:
        reported_head = match.group(1).lower()
        head = current_head.lower()
        status = "current" if head.startswith(reported_head) or reported_head.startswith(head) else "stale"
    return {"status": status, "text": section[:MAX_TEXT]}


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--shell-fields":
        result = extract(sys.stdin.read(), sys.argv[2])
        sys.stdout.buffer.write(result["status"].encode() + b"\0" + result["text"].encode() + b"\0")
        return 0
    if len(sys.argv) != 2:
        print("usage: author_tests.py [--shell-fields] <current-head>", file=sys.stderr)
        return 64
    print(json.dumps(extract(sys.stdin.read(), sys.argv[1]), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
