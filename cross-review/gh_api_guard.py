#!/usr/bin/env python3
"""Serialize cross-review GitHub requests and back off after rate limits or command timeouts."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


class GitHubApiCooldown(RuntimeError):
    """Raised when a GitHub request is suppressed during a shared cooldown."""


# Keep the legacy import used by agent-workflow's status commands.
RateLimitCooldown = GitHubApiCooldown


class ApiLockTimeout(subprocess.TimeoutExpired):
    """Raised when an API request cannot acquire the local serialization lock."""

    def __str__(self) -> str:
        return f"GitHub API lock wait expired: {super().__str__()}"


def state_dir() -> Path:
    configured = os.environ.get("CR_STATE_DIR") or os.environ.get("CROSS_REVIEW_STATE_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".cache/agent-workflow/cross-review/state"


def _read_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_state(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".gh-rate-limit-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def cooldown_remaining() -> int:
    value = _read_state(state_dir() / "gh-rate-limit.json")
    try:
        return max(0, int(float(value.get("retry_after", 0)) - time.time()))
    except (TypeError, ValueError):
        return 0


def cooldown_reason() -> str:
    reason = _read_state(state_dir() / "gh-rate-limit.json").get("reason")
    return reason if reason in {"rate_limit", "request_timeout"} else "github_api"


def rate_limit_reset_at(timeout: float = 5.0) -> float | None:
    """Return when an exhausted GitHub quota resets (epoch seconds), or None.

    `gh` does not print the Retry-After / x-ratelimit-reset headers on failure, so after a rate
    limit we ask the rate_limit endpoint, which does not count against the quota. Only core, graphql
    and search (what cross-review uses) with remaining == 0 matter; a secondary (abuse) limit leaves them non-zero and returns None.
    """
    try:
        result = subprocess.run(
            ["gh", "api", "rate_limit", "--jq",
             "[.resources | (.core, .graphql, .search) | select(. != null and .remaining == 0) | .reset] | max // empty"],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        value = float((result.stdout or "").strip())
    except ValueError:
        return None
    return value if result.returncode == 0 and value > 0 else None


def _record_cooldown(directory: Path, previous: dict[str, Any], reason: str) -> None:
    try:
        rate_failures = max(0, int(previous.get("failures", 0)))
        timeout_failures = max(0, int(previous.get("timeout_failures", 0)))
    except (TypeError, ValueError):
        rate_failures, timeout_failures = 0, 0
    if reason == "rate_limit":
        rate_failures += 1
        failures = rate_failures
        try:
            base = max(1, int(os.environ.get("CR_GH_RATE_LIMIT_BACKOFF_SECONDS", "60")))
            maximum = max(base, int(os.environ.get("CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS", "1800")))
        except ValueError:
            base, maximum = 60, 1800
    else:
        timeout_failures += 1
        failures = timeout_failures
        try:
            base = max(1, int(os.environ.get("CR_GH_TIMEOUT_BACKOFF_SECONDS", "30")))
            maximum = max(base, int(os.environ.get("CR_GH_TIMEOUT_BACKOFF_MAX_SECONDS", "300")))
        except ValueError:
            base, maximum = 30, 300
    delay = min(maximum, base * (2 ** min(failures - 1, 20)))
    if reason == "rate_limit":
        # 使い切ったときは GitHub が戻す時刻まで待つ（それより前に試しても失敗して回数を使うだけ）。
        # 上限は CR_GH_RATE_LIMIT_RESET_MAX_SECONDS（既定 3600）
        reset_at = rate_limit_reset_at()
        try:
            reset_cap = max(1, int(os.environ.get("CR_GH_RATE_LIMIT_RESET_MAX_SECONDS", "3600")))
        except ValueError:
            reset_cap = 3600
        if reset_at is not None:
            delay = max(delay, min(reset_cap, int(reset_at - time.time()) + 5))
    value: dict[str, Any] = {
        "reason": reason,
        "failures": rate_failures,
        "timeout_failures": timeout_failures,
        "last_failure": time.time(),
        "retry_after": time.time() + delay,
        "cooldown_seconds": delay,
    }
    value["failures" if reason == "rate_limit" else "timeout_failures"] = failures
    _write_state(directory / "gh-rate-limit.json", value)


def _rate_limited(result: subprocess.CompletedProcess) -> bool:
    message = f"{result.stderr or ''}\n{result.stdout or ''}".lower()
    return (
        "rate limit" in message
        or "secondary rate" in message
        or "too many requests" in message
        or "http 429" in message
    )


def run_gh(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """Run one gh command under a machine-local lock and shared transient cooldown."""
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_path = directory / "gh-rate-limit.json"
    lock_path = directory / "gh-api.lock"
    with lock_path.open("a", encoding="utf-8") as lock:
        os.chmod(lock_path, 0o600)
        try:
            request_timeout = max(0.05, float(kwargs.get("timeout", 12)))
        except (TypeError, ValueError):
            request_timeout = 12
        lock_wait_value = kwargs.pop("lock_wait", None)
        try:
            lock_wait = request_timeout if lock_wait_value is None else max(0.0, float(lock_wait_value))
        except (TypeError, ValueError):
            lock_wait = request_timeout
        deadline = time.monotonic() + lock_wait
        while True:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ApiLockTimeout(command, lock_wait)
                time.sleep(0.05)
        previous = _read_state(state_path)
        try:
            remaining = max(0, int(float(previous.get("retry_after", 0)) - time.time()))
        except (TypeError, ValueError):
            remaining = 0
        if remaining:
            reason = previous.get("reason", "github_api")
            raise GitHubApiCooldown(
                f"GitHub API cooldown active ({reason}; {remaining}s remaining); request suppressed"
            )

        check = bool(kwargs.pop("check", False))
        try:
            result = subprocess.run(command, check=False, **kwargs)
        except subprocess.TimeoutExpired:
            _record_cooldown(directory, previous, "request_timeout")
            raise
        if result.returncode and _rate_limited(result):
            _record_cooldown(directory, previous, "rate_limit")
        elif result.returncode == 0 and previous:
            state_path.unlink(missing_ok=True)

        if check and result.returncode:
            raise subprocess.CalledProcessError(
                result.returncode, command, output=result.stdout, stderr=result.stderr,
            )
        return result


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "--" or len(argv) == 1:
        print("usage: gh_api_guard.py -- gh <args...>", file=sys.stderr)
        return 64
    try:
        result = run_gh(argv[1:], capture_output=True, text=True,
                        timeout=float(os.environ.get("CR_GH_TIMEOUT", "12")))
    except GitHubApiCooldown as exc:
        print(str(exc), file=sys.stderr)
        return 75
    except subprocess.TimeoutExpired as exc:
        print(str(exc), file=sys.stderr)
        return 75
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

