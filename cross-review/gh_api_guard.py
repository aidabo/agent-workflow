#!/usr/bin/env python3
"""Serialize cross-review GitHub requests and back off after rate-limit responses."""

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


class RateLimitCooldown(RuntimeError):
    """Raised when a GitHub request is suppressed during a shared cooldown."""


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


def _rate_limited(result: subprocess.CompletedProcess) -> bool:
    message = f"{result.stderr or ''}\n{result.stdout or ''}".lower()
    return (
        "rate limit" in message
        or "secondary rate" in message
        or "too many requests" in message
        or "http 429" in message
    )


def run_gh(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """Run one gh command under a machine-local lock and shared rate-limit cooldown."""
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
        lock_wait = min(request_timeout, 2.0)
        deadline = time.monotonic() + lock_wait
        while True:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command, lock_wait)
                time.sleep(0.05)
        previous = _read_state(state_path)
        try:
            remaining = max(0, int(float(previous.get("retry_after", 0)) - time.time()))
        except (TypeError, ValueError):
            remaining = 0
        if remaining:
            raise RateLimitCooldown(
                f"GitHub API cooldown active ({remaining}s remaining); request suppressed"
            )

        check = bool(kwargs.pop("check", False))
        result = subprocess.run(command, check=False, **kwargs)
        if result.returncode and _rate_limited(result):
            try:
                failures = max(0, int(previous.get("failures", 0))) + 1
            except (TypeError, ValueError):
                failures = 1
            try:
                base = max(1, int(os.environ.get("CR_GH_RATE_LIMIT_BACKOFF_SECONDS", "60")))
                maximum = max(base, int(os.environ.get("CR_GH_RATE_LIMIT_BACKOFF_MAX_SECONDS", "1800")))
            except ValueError:
                base, maximum = 60, 1800
            delay = min(maximum, base * (2 ** min(failures - 1, 20)))
            _write_state(state_path, {
                "failures": failures,
                "last_failure": time.time(),
                "retry_after": time.time() + delay,
                "cooldown_seconds": delay,
            })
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
    except RateLimitCooldown as exc:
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

