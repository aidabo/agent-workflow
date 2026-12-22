#!/usr/bin/env python3
"""Select PR numbers from GitHub REST metadata for cron consumers."""

from __future__ import annotations

import argparse
import subprocess
import sys

from pr_metadata import list_pull_requests


def selected_pr_numbers(prs: list[dict], *, label: str = "", exclude_labels: set[str] | None = None,
                        exclude_drafts: bool = False) -> list[int]:
    excluded = exclude_labels or set()
    result = []
    for pr in prs:
        labels = {item.get("name") for item in pr.get("labels", []) if isinstance(item, dict)}
        if label and label not in labels:
            continue
        if excluded & labels or (exclude_drafts and pr.get("isDraft")):
            continue
        number = pr.get("number")
        if isinstance(number, int):
            result.append(number)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("repo")
    parser.add_argument("state", choices=("open", "closed", "all"))
    parser.add_argument("--label", default="")
    parser.add_argument("--exclude-label", action="append", default=[])
    parser.add_argument("--exclude-drafts", action="store_true")
    args = parser.parse_args()
    try:
        prs = list_pull_requests(args.repo, args.state)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"[cross-review] REST PR list failed: {exc}", file=sys.stderr)
        return 1
    for number in selected_pr_numbers(prs, label=args.label, exclude_labels=set(args.exclude_label),
                                      exclude_drafts=args.exclude_drafts):
        print(number)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
