#!/usr/bin/env python3
"""Synchronize one workflow review-state label onto a GitHub pull request."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path


LABELS = {
    "review-pending": ("workflow:review-pending", "D4C5F9"),
    "changes-requested": ("workflow:changes-requested", "D93F0B"),
    "reviewed": ("workflow:reviewed", "0E8A16"),
    "approved": ("workflow:approved", "1D76DB"),
    "needs-you": ("workflow:needs-you", "FBCA04"),
    "followup-active": ("workflow:followup-active", "5319E7"),
}
REVIEW_STATES = {"review-pending", "changes-requested", "reviewed", "approved", "needs-you"}


def report_verdict(path: Path) -> tuple[str, bool]:
    text = path.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"^## 判定\s*$\n\s*(APPROVE|CHANGES_REQUESTED|COMMENT)\b", text, re.MULTILINE)
    verdict = match.group(1) if match else ""
    tests_line = next((line for line in text.splitlines() if line.startswith("- tests:")), "")
    secrets_line = next((line for line in text.splitlines() if line.startswith("- secrets:")), "")
    failed = any(token in tests_line.lower() for token in ("fail", "✗", "error"))
    failed = failed or bool(secrets_line and not secrets_line.rstrip().endswith("none"))
    return verdict, failed


def classify_review_label(report_dir: Path, state_dir: Path, repo_name: str, pr: int,
                          head: str, reviewers: list[str]) -> str:
    if (state_dir / f"{repo_name}-{pr}.limit").exists():
        return "needs-you"
    results = []
    for reviewer in reviewers:
        path = report_dir / f"{repo_name}-pr{pr}-{head}-{reviewer}.md"
        if not path.is_file():
            return "review-pending"
        results.append(report_verdict(path))
    if not results:
        return "review-pending"
    if any(verdict == "CHANGES_REQUESTED" or failed for verdict, failed in results):
        return "changes-requested"
    if all(verdict == "APPROVE" and not failed for verdict, failed in results):
        return "approved"
    return "reviewed"


def sync_labels(repo: str, pr: int, state: str) -> None:
    label, color = LABELS[state]
    subprocess.run(
        ["gh", "label", "create", label, "-R", repo, "--color", color, "--force"],
        capture_output=True, text=True, timeout=15, check=True,
    )
    current = subprocess.run(
        ["gh", "pr", "view", str(pr), "-R", repo, "--json", "labels"],
        capture_output=True, text=True, timeout=15, check=True,
    )
    values = json.loads(current.stdout)
    existing = {item.get("name") for item in values.get("labels", []) if isinstance(item, dict)}
    command = ["gh", "pr", "edit", str(pr), "-R", repo]
    if state in REVIEW_STATES:
        for key in REVIEW_STATES:
            other = LABELS[key][0]
            if other != label and other in existing:
                command.extend(("--remove-label", other))
    if label not in existing:
        command.extend(("--add-label", label))
    if len(command) > 7:
        subprocess.run(command, capture_output=True, text=True, timeout=15, check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--repo-name", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--reviewer", action="append", default=[])
    parser.add_argument("--report-dir", required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--state", choices=sorted(LABELS))
    args = parser.parse_args()
    state = args.state or classify_review_label(
        Path(args.report_dir), Path(args.state_dir), args.repo_name, args.pr, args.head, args.reviewer,
    )
    sync_labels(args.repo, args.pr, state)
    print(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
