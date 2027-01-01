#!/usr/bin/env python3
"""Synchronize one workflow review-state label onto a GitHub pull request."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow.providers import NAMES  # noqa: E402

from gh_api_guard import ApiLockTimeout, run_gh

from status import summarize_report


LABELS = {
    "review-pending": ("workflow:review-pending", "D4C5F9"),
    "changes-requested": ("workflow:changes-requested", "D93F0B"),
    "reviewed": ("workflow:reviewed", "D29922"),
    "approved": ("workflow:approved", "1D76DB"),
    "needs-you": ("workflow:needs-you", "FBCA04"),
    "followup-active": ("workflow:followup-active", "5319E7"),
}
LABEL_DESCRIPTIONS = {
    "review-pending": "Current PR head is awaiting cross-review reports; not approved.",
    "changes-requested": "Current PR head has changes requested; not approved.",
    "reviewed": "All reports arrived with comments; human decision required, not approved.",
    "approved": "All expected reviewers approved the current head; plan gates may still apply.",
    "needs-you": "Cross-review needs human attention; not approved.",
    "followup-active": "Separate follow-up work is active for a reviewed head.",
}
METADATA_LABEL_COLORS = {
    "provider:claude": "1D76DB",
    "provider:codex": "2DA44E",
    "provider:deepseek": "D4A72C",
}
REVIEW_STATES = {"review-pending", "changes-requested", "reviewed", "approved", "needs-you"}
PROVIDERS = set(NAMES)


def resolve_author(labels: list[dict]) -> str:
    authors = {item["name"].split(":", 1)[1] for item in labels
               if isinstance(item, dict) and isinstance(item.get("name"), str)
               and item["name"].startswith("author:")}
    if len(authors) == 1 and authors <= PROVIDERS:
        return next(iter(authors))
    if authors:
        found = ", ".join(sorted(authors))
        print(f"[cross-review] warning: ambiguous author labels (found: {found}); pass --author to select the PR author", file=sys.stderr)
    return "unknown"


def report_verdict(path: Path) -> tuple[str, bool]:
    summary = summarize_report(path)
    return summary["verdict"], bool(summary["tests_failed"] or summary.get("secrets"))


def classify_review_label(report_dir: Path, state_dir: Path, repo_name: str, pr: int,
                          head: str, reviewers: list[str]) -> str:
    results = []
    for reviewer in reviewers:
        path = report_dir / f"{repo_name}-pr{pr}-{head}-{reviewer}.md"
        if not path.is_file():
            return "needs-you" if (state_dir / f"{repo_name}-{pr}.limit").exists() else "review-pending"
        results.append(report_verdict(path))
    if not results:
        return "needs-you" if (state_dir / f"{repo_name}-{pr}.limit").exists() else "review-pending"
    if any(verdict == "CHANGES_REQUESTED" or failed for verdict, failed in results):
        return "changes-requested"
    if all(verdict == "APPROVE" and not failed for verdict, failed in results):
        return "approved"
    return "reviewed"


def sync_labels(repo: str, pr: int, state: str, provider: str = "") -> None:
    label, color = LABELS[state]
    try:
        lock_wait = max(0.0, float(os.environ.get("CR_GH_LABEL_LOCK_WAIT_SECONDS", "1")))
    except ValueError:
        lock_wait = 1.0
    metadata = run_gh(
        ["gh", "api", f"repos/{repo}/pulls/{pr}"],
        capture_output=True, text=True, timeout=15, lock_wait=lock_wait, check=True,
    )
    metadata_values = json.loads(metadata.stdout)
    existing = {item.get("name") for item in metadata_values.get("labels", []) if isinstance(item, dict)}
    base_branch = (metadata_values.get("base") or {}).get("ref") or "main"
    if not provider:
        provider = resolve_author([{"name": name} for name in existing])
    metadata_labels = [f"base:{base_branch}"]
    if provider in PROVIDERS:
        metadata_labels.append(f"author:{provider}")
        metadata_labels.append(f"provider:{provider}")
    labels_to_add = set()
    for metadata_label in metadata_labels:
        if metadata_label not in existing:
            labels_to_add.add(metadata_label)
    labels_to_remove = set()
    if provider in PROVIDERS:
        for prefix in ("author:", "provider:"):
            for old_label in existing:
                if old_label.startswith(prefix) and old_label != f"{prefix}{provider}":
                    labels_to_remove.add(old_label)
    if state in REVIEW_STATES:
        for key in REVIEW_STATES:
            other = LABELS[key][0]
            if other != label and other in existing:
                labels_to_remove.add(other)
    if label not in existing:
        labels_to_add.add(label)
    for missing_label in sorted(labels_to_add):
        label_color = color if missing_label == label else METADATA_LABEL_COLORS.get(missing_label, "8E44AD")
        command = ["gh", "label", "create", missing_label, "-R", repo, "--color", label_color]
        if missing_label == label:
            command.extend(["--description", LABEL_DESCRIPTIONS.get(state, "")])
        else:
            command.extend(["--description", "PR target branch" if missing_label.startswith("base:") else "LLM provider that created the PR"])
        run_gh(command + ["--force"], capture_output=True, text=True,
               timeout=15, lock_wait=lock_wait, check=True)
    issue_labels_url = f"repos/{repo}/issues/{pr}/labels"
    if labels_to_add:
        run_gh(
            ["gh", "api", "-X", "POST", issue_labels_url, "--input", "-"],
            input=json.dumps({"labels": sorted(labels_to_add)}),
            capture_output=True, text=True, timeout=15, lock_wait=lock_wait, check=True,
        )
    for old_label in sorted(labels_to_remove):
        result = run_gh(
            ["gh", "api", "-X", "DELETE", f"{issue_labels_url}/{quote(old_label, safe='')}"],
            capture_output=True, text=True, timeout=15, lock_wait=lock_wait, check=False,
        )
        stderr = getattr(result, "stderr", "") or ""
        stdout = getattr(result, "stdout", "") or ""
        error = (stderr or stdout).strip()
        # A concurrent sync or manual label edit may remove the label after our
        # PR metadata read. Treat that already-removed state as idempotent.
        if result.returncode and not ("Label does not exist" in error and "404" in error):
            raise subprocess.CalledProcessError(
                result.returncode,
                getattr(result, "args", ["gh", "api", "-X", "DELETE", f"{issue_labels_url}/{quote(old_label, safe='')}"]),
                stdout,
                stderr,
            )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--repo-name", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--provider", default="")
    parser.add_argument("--reviewer", action="append", default=[])
    parser.add_argument("--report-dir", required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--state", choices=sorted(LABELS))
    args = parser.parse_args()
    os.environ["CR_STATE_DIR"] = args.state_dir
    state = args.state or classify_review_label(
        Path(args.report_dir), Path(args.state_dir), args.repo_name, args.pr, args.head, args.reviewer,
    )
    cache_kind = "followup" if state == "followup-active" else "review"
    cache = Path(args.state_dir) / f"{args.repo_name}-{args.pr}.workflow-{cache_kind}-label"
    cache_value = f"{args.head} {state}"
    # Do not short-circuit on the review cache: workflow labels can be removed
    # manually, and metadata labels may have been introduced after this head
    # was first reviewed. sync_labels() verifies and repairs them idempotently.
    try:
        sync_labels(args.repo, args.pr, state, args.provider)
    except ApiLockTimeout:
        # Optional labels are retried on a later pass; lock contention must not
        # turn an otherwise successful review into a warning storm.
        return 0
    except (subprocess.CalledProcessError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"[cross-review] label sync failed: {(getattr(exc, 'stderr', '') or str(exc)).strip()}", file=sys.stderr)
        return 1
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(cache_value + "\n", encoding="utf-8")
    print(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
