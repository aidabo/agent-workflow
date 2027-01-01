#!/usr/bin/env python3
"""Review status board for the monitor session (monitor.sh).

Main part: cross-review (../cross-review/status.sh) — a GitHub-like PR list, one line
per PR with its review state, author → reviewers and verdicts. It calls the GitHub API,
so it refreshes every 60 s normally and every 30 s
while a review is running; environment variables can override either interval.

Below it, one short line per tmux session with what each AI pane is doing, read from
the live pane screen: 作業中 (working) / 確認待ち (a dialog or permission prompt is
waiting for you) / 入力途中 (typed but not sent) / 待機 (idle). Detailed per-turn
notifications go to Discord (configure-stop-notify.sh), not here.

  status.py [--interval SEC] [--review-interval SEC] [--busy-review-interval SEC] [--once]

Keys: r = refresh now, i = choose and send a missing-review prompt to its reviewer pane, q = quit.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import math
import os
import re
import select
import shutil
import subprocess
import sys
import termios
import tempfile
import threading
import time
import tty
import unicodedata
from datetime import datetime
from pathlib import Path

import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow.providers import NAMES
from agent_workflow.context import check_path, context_projects, expand_path, resolve_context_data
from agent_workflow.monitor_data import (
    WORKFLOW_SEPARATOR,
    agent_current_tasks,
    display_width,
    format_orchestrator_lines,
    format_task_lines,
    interview_run_records,
    is_assignment_pending,
    is_pipeline_unassigned,
    merged_before_review_complete,
    pipeline_event_lines,
    plan_action_command,
    plan_guidance,
    plan_review_input_prompts,
    plan_user_action,
    short_text,
    state_records,
    state_root,
    task_display_count,
    task_display_records,
    task_records,
    task_summary,
    truncate_display,
    workflow_artifact_lines,
    workflow_artifact_tasks,
    workflow_attention_actions,
    workflow_compact_ids,
    workflow_docs_location,
    workflow_display_id,
    workflow_human_action_line,
    workflow_list_lines,
    workflow_pipeline_lines,
    workflow_selected_plan,
    workflow_warning_line,
)

HERE = Path(__file__).resolve().parent
CROSS_REVIEW_STATUS = HERE.parent / "cross-review" / "status.sh"
WORKFLOW_STATUS = HERE.parent / "bin" / "agent-status"


def review_state_dir() -> Path:
    configured = os.environ.get("CROSS_REVIEW_STATE_DIR")
    return Path(configured).expanduser() if configured else (
        Path.home() / ".cache/agent-workflow/cross-review/state"
    )


@contextlib.contextmanager
def review_poll_lock():
    """Allow only one monitor process to poll GitHub at a time.

    Multiple monitor panes are useful for different views, but they should not
    multiply the GitHub request stream.  A non-blocking flock keeps a second
    board on its last successful snapshot instead of waiting on the shared
    cross-review API lock and producing a misleading timeout.
    """
    state_dir = review_state_dir()
    lock_path = state_dir / "monitor-review-poll.lock"
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock_path.open("a", encoding="utf-8") as lock:
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def pane_send_lock(timeout: float | None = None):
    """Serialize assignment and human-selected prompt sends across monitors."""
    state_dir = review_state_dir()
    lock_path = state_dir / "monitor-pane-send.lock"
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock_path.open("a", encoding="utf-8") as lock:
        os.chmod(lock_path, 0o600)
        if timeout is None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + max(0.0, timeout)
            while True:
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("pane send lock timed out")
                    time.sleep(min(0.05, remaining))
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def review_snapshot_path() -> Path:
    return review_state_dir() / "monitor-review-status.txt"


def read_review_snapshot() -> tuple[list[str], float] | None:
    path = review_snapshot_path()
    try:
        updated = path.stat().st_mtime
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    return (lines, updated) if lines else None


def write_review_snapshot(lines: list[str]) -> None:
    path = review_snapshot_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".monitor-review-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines))
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass

RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
RED, GREEN, YELLOW, MAGENTA, CYAN, BLINK = "\033[31m", "\033[32m", "\033[33m", "\033[35m", "\033[36m", "\033[5m"

ANSI = re.compile(r"\x1b\[[0-9;]*m")
DIM_SPAN = re.compile(r"\x1b\[2m.*?(\x1b\[0m|\x1b\[22m|$)")
SPINNER_TITLE = re.compile(r"^[⠀-⣿]")          # braille spinner in the pane title
CLAUDE_SPINNER = re.compile(r"…\s*\((\d+[hms]\s*)+")     # Claude Code: "Thinking… (39s ·"
# Input prompts: codex "›", Claude Code "❯", gemini "> " (busy: "esc to cancel").
INPUT_PROMPTS = ("›", "❯", "> ")
CHOICE = re.compile(r"^\d+\.\s")                          # "❯ 1. Yes" — permission / dialog choice

STATES = {
    "busy": ("作業中", CYAN),
    "attention": ("確認待ち", YELLOW + BOLD),
    "typing": ("入力途中", DIM),
    "idle": ("待機", DIM),
}

TASK_STATE_COLORS = {
    "busy": CYAN,
    "waiting_user": YELLOW + BOLD,
    "needs_human": YELLOW + BOLD,
    "blocked": RED + BOLD,
    "stale": RED + BOLD,
    "done": DIM,
    "idle": DIM,
}
TASK_TEST_COLORS = {"passed": DIM, "running": CYAN, "failed": RED + BOLD}
TASK_REVIEW_COLORS = {
    "approved": DIM,
    "pending": YELLOW,
    "changes_requested": RED + BOLD,
    "needs_you": YELLOW + BOLD,
}


def truncate_ansi(text: str, limit: int) -> str:
    """Truncate a colored line by display width while preserving colors before the cut."""
    output: list[str] = []
    used = 0
    for token in re.split(r"(\x1b\[[0-9;]*m)", text):
        if not token:
            continue
        if ANSI.fullmatch(token):
            output.append(token)
            continue
        for char in token:
            char_width = 2 if unicodedata.east_asian_width(char) in "WF" else 1
            if used + char_width > max(0, limit - 1):
                return "".join(output) + "…" + RESET
            output.append(char)
            used += char_width
    return "".join(output)


def color_task_line(line: str, record: dict) -> str:
    """Color a task row by state and nest distinct test/review outcome colors within it."""
    state = short_text(record.get("state"), 16)
    row_color = TASK_STATE_COLORS.get(state, "")
    if state in TASK_STATE_COLORS:
        line = f"{row_color}{line}{RESET}"
    test = record.get("test")
    if isinstance(test, dict):
        value = short_text(test.get("status"), 24)
        if value in TASK_TEST_COLORS:
            marker = f"test={value}"
            line = line.replace(marker, f"test={TASK_TEST_COLORS[value]}{value}{RESET}{row_color}", 1)
    review = record.get("review")
    if isinstance(review, dict):
        value = short_text(review.get("status"), 20)
        if value in TASK_REVIEW_COLORS:
            marker = f"review={value}"
            line = line.replace(marker, f"review={TASK_REVIEW_COLORS[value]}{value}{RESET}{row_color}", 1)
    return line


def color_task_lines(lines: list[str], records: list[dict], include_unassigned: bool = False,
                     include_pending: bool = False, offset: int = 0,
                     include_completed: bool = False) -> list[str]:
    visible = iter(task_display_records(records, include_unassigned, include_pending, include_completed)[offset:])
    colored = []
    for line in lines:
        record = next(visible, None) if not line.lstrip().startswith(("…", "表示")) else None
        colored.append(color_task_line(line, record) if record else line)
    return colored


# ── tmux / processes ─────────────────────────────────────────
def run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def process_children() -> dict[int, list[str]]:
    children: dict[int, list[str]] = {}
    for line in run("ps", "-eo", "pid=,ppid=,args=").splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(parts[2])
    return children


_INTERPRETERS = ("bash", "sh", "dash", "zsh", "node", "python", "python3", "perl", "ruby")


def _is_deepseek(args: str) -> bool:
    """Match the command name, not a fixed path (deepseek may live anywhere)."""
    launcher = os.environ.get("DEEPSEEK_LAUNCHER", "")
    if launcher and launcher in args:
        return True
    toks = args.split()
    if not toks:
        return False
    if os.path.basename(toks[0]) in _INTERPRETERS and len(toks) > 1:
        toks = toks[1:]
    return os.path.basename(toks[0]) == "deepseek"


def _is_codex(args: str) -> bool:
    toks = args.split()
    if not toks:
        return False
    if os.path.basename(toks[0]) in _INTERPRETERS and len(toks) > 1:
        toks = toks[1:]
    return os.path.basename(toks[0]) in {"codex", "codex.js"}


def _provider_from_pid(pid: int) -> str:
    """Read the canonical provider identity inherited by a pane process.

    DeepSeek intentionally execs Claude Code, so the executable name is not a
    reliable provider signal. Only the two identity variables are inspected;
    their values are never rendered or logged.
    """
    proc_root = os.environ.get("AGENT_NOTIFY_PROC_ROOT", "/proc")
    try:
        data = (Path(proc_root) / str(pid) / "environ").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return ""
    for item in data:
        if item.startswith(b"CROSS_REVIEW_AGENT="):
            value = item.split(b"=", 1)[1].decode("utf-8", "ignore")
        elif item.startswith(b"AGENT_WORKFLOW_PROVIDER="):
            value = item.split(b"=", 1)[1].decode("utf-8", "ignore")
        else:
            continue
        if value in NAMES:
            return value
    return ""


def _process_children_with_pids(shell_pid: int) -> list[tuple[int, str]]:
    """Return direct child PIDs and command lines for provider inspection."""
    children = []
    for line in run("ps", "-eo", "pid=,ppid=,args=").splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1] == str(shell_pid):
            children.append((int(parts[0]), parts[2]))
    return children


def agent_of(shell_pid: int, children: dict[int, list[str]], title: str = "") -> str:
    """Which AI CLI runs in the pane (same rules as cross-review/notify.sh)."""
    # The pane shell receives provider exports through send-keys after it has
    # started, so its own /proc environment is stale. Inspect only the direct
    # CLI child process, whose environment contains the final provider value.
    for child_pid, _args in _process_children_with_pids(shell_pid):
        provider = _provider_from_pid(child_pid)
        if provider:
            return provider
    # DeepSeek's launcher intentionally execs Claude Code against the DeepSeek
    # endpoint, so the direct child is named ``claude``. The pane title is set
    # from agents.yaml and preserves the configured provider identity.
    if "[provider=deepseek]" in title.lower():
        return "deepseek"
    for args in children.get(shell_pid, []):
        if _is_deepseek(args):
            return "deepseek"
        if _is_codex(args):
            return "codex"
        if args == "claude" or args.startswith("claude "):
            return "claude"
    return ""


def classify(pane_id: str, title: str) -> str:
    raw = run("tmux", "capture-pane", "-e", "-p", "-t", pane_id).splitlines()
    plain = [ANSI.sub("", line) for line in raw]
    tail = "\n".join(plain[-12:])
    if SPINNER_TITLE.match(title) or "esc to interrupt" in tail or "esc to cancel" in tail or CLAUDE_SPINNER.search(tail):
        return "busy"
    idx = max((i for i, l in enumerate(plain) if l.lstrip().startswith(INPUT_PROMPTS)), default=-1)
    if idx < 0:
        return "attention"                       # no input box: a dialog is open
    text = ANSI.sub("", DIM_SPAN.sub("", raw[idx])).strip()[1:].strip()
    if text.startswith("Type your message or @path/to/file"):   # gemini の placeholder（薄字でないこともある）
        text = ""
    if CHOICE.match(text):
        return "attention"
    return "typing" if text else "idle"


def current_session() -> str:
    pane = os.environ.get("TMUX_PANE")
    return run("tmux", "display-message", "-p", "-t", pane, "#S").strip() if pane else ""


def agent_pane_states() -> dict[str, list[tuple[str, str, str]]]:
    """Return worker agent panes, excluding only this monitor pane and reserved roles."""
    monitor_pane = os.environ.get("AGENT_WORKFLOW_MONITOR_PANE_ID") or os.environ.get("TMUX_PANE", "")
    children = process_children()
    # Same default as main(): the workspace is the monitor's folder unless set.
    scope = Path(os.environ.get("AGENT_WORKFLOW_WORKSPACE") or os.getcwd()).expanduser().resolve()
    panes: dict[str, list[tuple[str, str, str]]] = {}
    fmt = "#{session_name}\t#{pane_id}\t#{pane_pid}\t#{pane_title}\t#{pane_current_path}\t#{@aw_role}\t#{@aw_provider}"
    for line in run("tmux", "list-panes", "-a", "-F", fmt).splitlines():
        parts = line.split("\t", 6)
        if len(parts) == 6:
            parts.append("")
        if len(parts) != 7 or (monitor_pane and parts[1] == monitor_pane) or not parts[2].isdigit():
            continue
        _session, pane_id, pid, title, current_path, role, tagged = parts
        # Orchestrator provider panes are a persistent bot surface. Never use
        # them as worker delivery targets, even when their prompt is idle.
        if role in {"orchestrator", "provider", "monitor"}:
            continue
        # Only this workspace's panes: another project's monitor/agents are not ours to count or feed.
        if current_path and not (Path(current_path).resolve() == scope or scope in Path(current_path).resolve().parents):
            continue
        # A worker pane's tag names its job; the CLI/LLM inside may be anything (claude CLI with DeepSeek...).
        agent = tagged if role == "worker" and SAFE_PROVIDER.fullmatch(tagged or "") else agent_of(int(pid), children, title)
        if agent:
            panes.setdefault(agent, []).append((pane_id, classify(pane_id, title), current_path))
    return panes


STALE_WARNING = "task state is stale; human confirmation required"
def _cli_process(shell_pid: int) -> str:
    """pid of the CLI the pane shell runs, or "" when only the shell is there."""
    for child_pid, _args in _process_children_with_pids(shell_pid):
        return str(child_pid)
    return ""


def _worker_panes(scope: Path) -> list[list[str]]:
    """Tagged worker panes of this workspace: [pane_id, shell_pid, provider, seen_cli_pid, resumed]."""
    fmt = "#{pane_id}\t#{pane_pid}\t#{pane_current_path}\t#{@aw_role}\t#{@aw_provider}\t#{@aw_cli_pid}\t#{@aw_resumed}"
    panes = []
    for line in run("tmux", "list-panes", "-a", "-F", fmt).splitlines():
        parts = line.split("\t")
        if len(parts) != 7 or parts[3] != "worker" or not SAFE_PROVIDER.fullmatch(parts[4]) or not parts[1].isdigit():
            continue
        path = Path(parts[2]).resolve() if parts[2] else None
        if path is None or not (path == scope or scope in path.parents):
            continue                                        # another project's pane: never read, mark or feed it
        panes.append([parts[0], parts[1], parts[4], parts[5], parts[6]])
    return panes


def _resume_candidates(workspace: str, state_root_arg: str | None, runner) -> list[dict]:
    result = runner([str(WORKFLOW_STATUS), "resume", "--workspace", workspace,
                     *(["--state-root", state_root_arg] if state_root_arg else [])],
                    capture_output=True, text=True, timeout=30, check=False)
    try:
        data = json.loads(result.stdout or "{}")
    except (ValueError, TypeError):
        return []
    return data.get("resume_candidates", []) if isinstance(data, dict) else []


from agent_workflow.resume_select import select_candidate  # noqa: E402


def resume_restarted_panes(workspace: str, state_root_arg: str | None, runner=subprocess.run) -> list[str]:
    """When the CLI in a tagged worker pane restarts, send that job's resume prompt once.

    The pane is known by its @aw_provider tag (its job), not by the CLI or LLM, and only panes inside this
    workspace count. The monitor keeps the CLI pid on the pane (@aw_cli_pid): the first sight only records
    it (`start` sends its own resume prompt), a later change is a restart. `tag-pane` sets it to "none", so
    the first CLI started there counts as a restart. Each send is decided again under the pane-send lock
    from fresh `resume` output, and marked on the pane (@aw_resumed=<cli pid>:<task>) so two monitors or two
    panes of the same job never send the same task.
    """
    from agent_workflow import orch_tick
    from agent_workflow.status import state_root as resolve_root
    scope = Path(workspace).expanduser().resolve()
    root = resolve_root(scope, state_root_arg or None)
    if orch_tick.automation_disabled(root):
        return []
    waiting = []
    for pane_id, shell_pid, _provider, seen, resumed in _worker_panes(scope):
        cli_pid = _cli_process(int(shell_pid))
        if cli_pid != seen:
            run("tmux", "set-option", "-p", "-t", pane_id, "@aw_cli_pid", cli_pid or "none")
            if seen == "" or not cli_pid:
                continue                                    # first sight, or the CLI just exited
        if cli_pid and not resumed.startswith(f"{cli_pid}:"):
            waiting.append(pane_id)                         # restarted, not resumed yet for this CLI
    sent = []
    for pane_id in waiting:
        title = run("tmux", "display-message", "-p", "-t", pane_id, "#{pane_title}").strip()
        if classify(pane_id, title) != "idle":
            continue                                        # the CLI is still starting: next tick
        try:
            with pane_send_lock(timeout=2.0):
                pane = next((p for p in _worker_panes(scope) if p[0] == pane_id), None)
                if pane is None:
                    continue                                # closed or re-tagged meanwhile
                _pane, shell_pid, provider, _seen, resumed = pane
                cli_pid = _cli_process(int(shell_pid))
                if not cli_pid or resumed.startswith(f"{cli_pid}:"):
                    continue
                # Only marks of the CLI now running in each pane: this pane's own old mark must not block its task.
                taken = {p[4].split(":", 1)[1] for p in _worker_panes(scope)
                         if ":" in p[4] and p[0] != pane_id and p[4].split(":", 1)[0] == _cli_process(int(p[1]))}
                candidates = _resume_candidates(workspace, state_root_arg, runner)
                for item in candidates:
                    # The pane of this very job came back: a task stale only because its agent stopped is resumed.
                    if item.get("agent") == provider and item.get("warning") == [STALE_WARNING]:
                        item["auto_resume"] = True
                candidate = select_candidate({"resume_candidates": candidates}, {provider}, root, taken)
                if candidate:
                    ok, _detail = send_prompt_to_pane(pane_id, candidate["prompt"])
                    if not ok:
                        continue                            # not marked: tried again next tick
                    sent.append(f"{pane_id}:{candidate['task_id']}")
                # Marked only after a send (or when nothing is to resume, so it is not asked every tick).
                run("tmux", "set-option", "-p", "-t", pane_id, "@aw_resumed",
                    f"{cli_pid}:{candidate['task_id'] if candidate else ''}")
        except TimeoutError:
            continue
    return sent





def idle_delivery_target(rows: list[tuple[str, str, str]], workspace: str, repo_dir: object) -> str | None:
    """Choose one idle pane in the task repo or the generic workspace root."""
    workspace_path = Path(workspace).expanduser().resolve()
    repo_path = None
    if isinstance(repo_dir, str) and repo_dir:
        candidate = Path(repo_dir).expanduser()
        repo_path = (candidate if candidate.is_absolute() else workspace_path / candidate).resolve()
    matches = []
    for pane_id, state, current_path in rows:
        if state != "idle" or not current_path:
            continue
        pane_path = Path(current_path).expanduser().resolve()
        if repo_path is not None:
            allowed = pane_path == workspace_path or pane_path == repo_path or repo_path in pane_path.parents
        else:
            allowed = pane_path == workspace_path or workspace_path in pane_path.parents
        if allowed:
            matches.append(pane_id)
    return matches[0] if len(matches) == 1 else None


def workflow_review_prompt_options(requirements: list[dict], plans: list[dict], tasks: list[dict]) -> list[dict]:
    """Return exact missing-review prompts that have one unambiguous reviewer."""
    ids = workflow_compact_ids(requirements, plans, tasks)
    options = []
    for plan in plans:
        if not merged_before_review_complete(plan):
            continue
        review = plan.get("ai_review") if isinstance(plan.get("ai_review"), dict) else {}
        missing = review.get("missing_reviewers")
        if not isinstance(missing, list) or len(missing) != 1:
            continue
        agent = missing[0]
        plan_id = plan.get("plan_id")
        if not isinstance(agent, str) or agent not in NAMES or not isinstance(plan_id, str):
            continue
        label = ids.get(plan_id, workflow_display_id(plan_id, 18, "plan"))
        prompt = next((body for title, body in plan_review_input_prompts(
            label, plan, workflow_docs_location(plan)
        ) if title == "入力文・不足review"), None)
        if not prompt:
            continue
        options.append({
            "label": label,
            "plan_id": plan_id,
            "agent": agent,
            "repo_dir": plan.get("repo_dir"),
            "prompt": prompt,
        })
    return options


def review_prompt_delivery_candidates(options: list[dict], panes: dict[str, list[tuple[str, str, str]]],
                                      workspace: str, active_agents: set[str] | None = None) -> list[dict]:
    """Attach a unique idle worker pane to each sendable review prompt."""
    candidates = []
    for option in options:
        if active_agents and option["agent"] in active_agents:
            continue
        pane_id = review_prompt_pane_target(panes.get(option["agent"], []), workspace, option.get("repo_dir"))
        if pane_id:
            candidates.append({**option, "pane_id": pane_id})
    return candidates


def review_prompt_pane_target(rows: list[tuple[str, str, str]], workspace: str, repo_dir: object) -> str | None:
    """Require a unique idle pane in the target repository or one of its worktrees."""
    if not isinstance(repo_dir, str) or not repo_dir.strip():
        return None
    workspace_path = Path(workspace).expanduser().resolve()
    candidate = Path(repo_dir).expanduser()
    repo_path = (candidate if candidate.is_absolute() else workspace_path / candidate).resolve()
    target_git_dir = git_common_dir(repo_path)
    if target_git_dir is None:
        return None
    matches = []
    for pane_id, state, current_path in rows:
        if state != "idle" or not current_path:
            continue
        pane_git_dir = git_common_dir(Path(current_path).expanduser().resolve())
        if pane_git_dir == target_git_dir:
            matches.append(pane_id)
    return matches[0] if len(matches) == 1 else None


def git_common_dir(path: Path) -> Path | None:
    """Resolve the common Git directory used to identify linked worktrees."""
    if not path.is_dir():
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    common = Path(result.stdout.strip()).expanduser()
    return (common if common.is_absolute() else path / common).resolve()


def send_prompt_to_pane(pane_id: str, prompt: str, *, runner=subprocess.run, delay: float = 0.3) -> tuple[bool, str]:
    """Paste a confirmed prompt into one tmux pane and submit it."""
    buffer_name = f"agent-workflow-review-{os.getpid()}-{time.time_ns()}"
    try:
        loaded = runner(["tmux", "load-buffer", "-b", buffer_name, "-"], input=prompt,
                        capture_output=True, text=True, timeout=5, check=False)
        if loaded.returncode != 0:
            return False, loaded.stderr.strip() or "tmux buffer load failed"
        pasted = runner(["tmux", "paste-buffer", "-p", "-b", buffer_name, "-t", pane_id, "-d"],
                        capture_output=True, text=True, timeout=5, check=False)
        if pasted.returncode != 0:
            runner(["tmux", "delete-buffer", "-b", buffer_name], capture_output=True,
                   text=True, timeout=5, check=False)
            return False, pasted.stderr.strip() or "tmux paste failed"
        time.sleep(max(0.0, min(delay, 2.0)))
        sent = runner(["tmux", "send-keys", "-t", pane_id, "C-m"],
                      capture_output=True, text=True, timeout=5, check=False)
        if sent.returncode != 0:
            runner(["tmux", "send-keys", "-t", pane_id, "C-c"],
                   capture_output=True, text=True, timeout=5, check=False)
            return False, sent.stderr.strip() or "submit key failed; pasted prompt cleared"
        return True, "sent"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def choose_and_send_review_prompt(fd: int, plans: list[dict], requirements: list[dict], tasks: list[dict],
                                  workspace: str, panes: dict[str, list[tuple[str, str, str]]]) -> str:
    """Show a numbered destination menu; a number key confirms and sends one prompt."""
    options = workflow_review_prompt_options(requirements, plans, tasks)
    terminal = shutil.get_terminal_size((120, 24))
    active_agents = set(agent_current_tasks(records=tasks))
    candidates = review_prompt_delivery_candidates(
        options, panes, workspace, active_agents,
    )[:min(9, max(1, (terminal.lines - 4) // 2))]
    lines = ["不足reviewの入力文を送信", "repoが一致する一意な待機paneへ送ります。番号で送信、番号以外のキーで取消。"]
    for index, item in enumerate(candidates, 1):
        lines.append(f" {index}. {item['label']} → {item['agent']} pane {item['pane_id']}")
        lines.append("   " + truncate_display(item["prompt"], max(24, terminal.columns - 3)))
    if not candidates:
        lines.append("送信可能な候補がありません（不足reviewerが1名か、repo一致の一意な待機paneか確認）。")
        lines.append("任意のキーでmonitorに戻ります。")
    sys.stdout.write("\033[H\033[J" + "\n".join(lines) + "\n")
    sys.stdout.flush()
    if not candidates:
        ready, _, _ = select.select([fd], [], [], 15)
        if ready:
            os.read(fd, 1024)
        return "送信可能なreviewer paneなし"
    ready, _, _ = select.select([fd], [], [], 30)
    if not ready:
        return "review prompt送信をtimeoutで取消"
    key = os.read(fd, 32).decode(errors="ignore").strip()
    if "\x1b" in key or "q" in key or "Q" in key:
        return "review prompt送信を取消"
    if len(key) != 1 or key not in "123456789" or int(key) > len(candidates):
        return "review prompt送信を取消"
    selected = candidates[int(key) - 1]
    # Re-scan panes immediately before dispatch so an idle pane that became busy
    # or ambiguous while the menu was open never receives the prompt.
    try:
        with pane_send_lock(timeout=2.0):
            current_root = state_root()
            current_options = workflow_review_prompt_options(
                state_records("requirements", current_root), state_records("plans", current_root),
                task_records(current_root),
            )
            current_option = next((item for item in current_options
                                   if item["plan_id"] == selected["plan_id"]
                                   and item["agent"] == selected["agent"]), None)
            if (current_option is None or current_option["prompt"] != selected["prompt"]
                    or current_option.get("repo_dir") != selected.get("repo_dir")):
                return f"{selected['label']} のreview状態がメニュー表示後に変わったため未送信。monitorを更新してください"
            current_tasks = task_records(current_root)
            if selected["agent"] in agent_current_tasks(records=current_tasks):
                return f"{selected['label']} → {selected['agent']} はtask進行中のため未送信"
            current_pane = review_prompt_pane_target(
                agent_pane_states().get(selected["agent"], []), workspace, current_option.get("repo_dir"),
            )
            if current_pane != selected["pane_id"]:
                return f"{selected['label']} → {selected['agent']} paneが一意に待機していないため未送信"
            ok, detail = send_prompt_to_pane(selected["pane_id"], selected["prompt"])
    except TimeoutError:
        return "他のmonitorがpane送信中のため未送信"
    return (f"{selected['label']} → {selected['agent']} pane {selected['pane_id']} に送信"
            if ok else f"{selected['label']} の送信失敗: {short_text(detail, 120)}")


def idle_auto_assign_agents(agents: list[str], panes: dict[str, list[tuple[str, str, str]]], workspace: str) -> list[str]:
    """Only assign to an unambiguous idle worker pane in this workspace."""
    return [agent for agent in agents if idle_delivery_target(panes.get(agent, []), workspace, workspace)]


def assignment_context(workspace: str, state_root_dir: str, event: dict) -> dict:
    context_file = Path(workspace).expanduser() / "agent-context.json"
    if not context_file.is_file():
        return {"status": "not_configured"}

    try:
        config = json.loads(context_file.read_text(encoding="utf-8"))
        projects = context_projects(config)
        project = event.get("project")
        if project not in projects:
            repo = event.get("repo")
            matches = [name for name, value in projects.items()
                       if isinstance(value, dict) and repo and value.get("repo") == repo]
            if len(matches) == 1:
                project = matches[0]
            else:
                repo_dir = event.get("repo_dir")
                matches = []
                if isinstance(repo_dir, str) and repo_dir:
                    workspace_path = expand_path(str(config.get("workspace_root", "")), context_file.parent)
                    allow_external = bool(config.get("allow_external_nonsecret", False))
                    task_repo = expand_path(repo_dir, workspace_path)
                    try:
                        check_path(task_repo, workspace_path, allow_external)
                    except (OSError, ValueError):
                        task_repo = None

                    def common_git_dir(path: Path | None) -> Path | None:
                        if path is None or not path.is_dir():
                            return None
                        result = subprocess.run(
                            ["git", "-C", str(path), "rev-parse", "--git-common-dir"],
                            capture_output=True, text=True, timeout=2, check=False,
                        )
                        if result.returncode != 0 or not result.stdout.strip():
                            return None
                        common = Path(result.stdout.strip())
                        return (common if common.is_absolute() else path / common).resolve()

                    task_git_dir = common_git_dir(task_repo)
                    for name, value in projects.items():
                        if not isinstance(value, dict) or not isinstance(value.get("repo_dir"), str):
                            continue
                        try:
                            configured_repo = expand_path(value["repo_dir"], workspace_path)
                            check_path(configured_repo, workspace_path, allow_external)
                        except (OSError, ValueError):
                            continue
                        if configured_repo == task_repo:
                            matches.append(name)
                            continue
                        project_git_dir = common_git_dir(configured_repo)
                        if task_git_dir is not None and task_git_dir == project_git_dir:
                            matches.append(name)
                project = matches[0] if len(matches) == 1 else None

        task_file = None
        task_id = event.get("task_id")
        if isinstance(task_id, str) and task_id not in {".", ".."} and re.fullmatch(r"[A-Za-z0-9._-]+", task_id):
            root = Path(state_root_dir).expanduser() if state_root_dir else Path(workspace) / ".agent-workflow" / "state"
            candidate = (root / "tasks" / f"{task_id}.json").resolve()
            if root.resolve() in candidate.parents and candidate.is_file():
                task_file = str(candidate)
        return resolve_context_data(config, context_file, project, task_file)
    except (OSError, ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        return {"error": f"could not resolve agent context: {type(exc).__name__}: {exc}"}


def assignment_prompt(event: dict, workspace: str | None = None, state_root_dir: str = "") -> str:
    lines = [
        "これはagent-workflowから自動割当されたtaskです。内容を確認して作業を開始してください。",
        f"task_id: {event.get('task_id') or '(unknown)'}",
        f"plan_id: {event.get('plan_id') or '(none)'}",
        f"summary: {event.get('summary') or '(none)'}",
        f"goal: {event.get('goal') or '(none)'}",
        f"next_action: {event.get('next_action') or '(none)'}",
        f"repo: {event.get('repo') or '(none)'}",
        f"worktree: {event.get('repo_dir') or '(none)'}",
        f"branch: {event.get('branch') or '(not created)'}",
        f"base_branch: {event.get('base_branch') or '(main unless explicitly changed)'}",
    ]
    criteria = event.get("acceptance_criteria")
    if isinstance(criteria, list) and criteria:
        lines.append("acceptance_criteria:")
        lines.extend(f"- {value}" for value in criteria if isinstance(value, str))
    if event.get("plan_work") is True:
        is_draft = str(event.get("task_id") or "").startswith("plan-work-draft-")
        plan_kind = "task草案作成" if is_draft else "plan/taskレビュー"
        lines.extend([
            f"現在: {plan_kind}",
            "このpaneで行うこと: planとtask草案、既存review findingsを確認して修正する",
            "完了条件: plan/taskを再レビュー可能な状態にし、確認した内容をnext_actionへ記録する",
            "完了後: controllerがdocs PRとcross-reviewを進める。plan approveとmergeは人が行う",
        ])
        review_findings = event.get("review_findings")
        if isinstance(review_findings, list) and review_findings:
            lines.append("review findings:")
            lines.extend(f"- {str(value)[:1200]}" for value in review_findings[:12] if isinstance(value, str))
        if is_draft:
            lines.extend([
                "各実装task draftにはrepo=owner/nameとworkspace内のrepo_dirを記録してください。",
                "plan内で対象repositoryが複数になる場合や特定できない場合は、推測せずneeds_humanとして理由を記録してください。",
                "docs artifactのmaterialize、docs PR作成、cross-review結果の取込はcontroller/monitorが行います。通常repositoryへworkflow docsを書かないでください。",
            ])
    if workspace:
        resolved = assignment_context(workspace, state_root_dir, event)
        if resolved.get("status") == "not_configured":
            lines.append("agent-context.json は未設定です。割当 task に示された repository/path を使い、設定がないこと自体はエラーとして扱わないでください。")
        else:
            lines.extend([
                "解決済み agent-context.json（read-only）:",
                json.dumps(resolved, ensure_ascii=False, indent=2),
            ])
            if "error" in resolved:
                lines.append("context 解決に失敗しました。設定を変更せず、このエラーを報告してください。")
            else:
                lines.extend([
                    "task の screenshots は明示された対象画像です。available_images は screenshot_dirs 内の候補なので、task screenshots を優先し、必要な場合だけ最近画像を確認してください。",
                    "screenshots がある場合はその絶対パスの画像を開いて確認してください。available_images は screenshot_dirs 内の最近20件です。",
                ])
    cross_review_protocol = HERE.parent / "cross-review" / "PROTOCOL.md"
    lines.extend([
        f"PR/reviewを扱う前にこのルールを読み、従ってください: {cross_review_protocol}",
        "cross-review通知は副作業です。現在のtask_id/branch/phase/state/checkpoint/next_action/担当paneを維持し、reviewは専用backend subprocess/subagentとreview worktreeで行ってください。メインpaneをreviewerに切り替えたり、他paneへreview指示を送ったりしないでください。",
        '`CROSS_REVIEW_ROLE=reviewer` の場合は inbox を見ず、PROTOCOL.md の reviewer 規則に従って依頼されたレビューだけを返してください。',
        '通常taskでは作業開始時と区切りに `ls "$CROSS_REVIEW_HOME/inbox/$CROSS_REVIEW_AGENT"` で通知を確認してください。',
        "agent-context.json は workspace の read-only context 設定です。product data や task の正本ではありません。",
        "agent-context.json 自体は編集しないでください。",
        "作業開始前に既存checkpointやtask履歴があれば前セッションの内容、対象repositoryのdocs/**、AGENTS.mdなどのルール文書、task JSONを確認してください。",
        "git status、現在のbranch、HEAD、既存PR・review結果・未push変更を確認してください。",
        "plan approve、task assign、merge、未merge・未push・未確認・他task利用中・remote保持方針不明のbranch/worktree削除は勝手に実行せず、矛盾や不明点はneeds_humanとして報告してください。",
        "同じtask_idでstatus begin/heartbeat/test/checkpoint/endを更新してください。",
        ("これは計画・レビュー用taskです。planとtask草案をまとめて確認し、実装branchやPRの作成は必要と判断されるまで行わないでください。"
         if event.get("plan_work") is True else
         "これは動画を作るtaskです。branch・commit・PRは作らず、goalの作業フォルダだけで作業してください。"
         if event.get("task_kind") == "video" else
         "既存PRや未push変更を確認したうえで、同じ目的の既存branch/worktreeがあれば再利用し、無ければ専用branchを作成してください。"),
    ])
    if event.get("assignment_id"):
        lines.insert(2, f"assignment_id: {event['assignment_id']}")
        lines.append(f"statusとcheckpointには毎回 --assignment-id {event['assignment_id']} を指定してください。")
        lines.append("再割当後は古いassignment_idが拒否されます。拒否されたら作業を止め、最新通知とresume出力を確認してください。")
    return "\n".join(lines)


def workflow_status_command(workspace: str, state_root: str, *args: str) -> list[str]:
    command = [str(WORKFLOW_STATUS), *args, "--workspace", workspace]
    if state_root:
        command.extend(("--state-root", state_root))
    return command


def workflow_pipeline_notice(result: object) -> str:
    """Summarize the latest controller decision for its dedicated monitor row."""
    if getattr(result, "returncode", 1) != 0:
        return "pipeline sync failed"
    try:
        payload = json.loads(getattr(result, "stdout", ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return "pipeline sync unavailable"
    if not isinstance(payload, dict):
        return "pipeline sync unavailable"
    priority = {
        "needs_human": "人判断待ち", "changes_requested": "指摘あり",
        "pending": "cross-review待ち", "approved": "review承認",
    }
    workflows = payload.get("workflows", [])
    candidates = [item for item in workflows if isinstance(item, dict) and item.get("state") in priority] if isinstance(workflows, list) else []
    current = min(candidates, key=lambda item: list(priority).index(item["state"])) if candidates else None
    if current:
        reason = short_text(current.get("reason") or "", 28)
        return (f"plan={current.get('plan_id')} {priority[current['state']]}"
                + (f": {reason}" if reason else ""))
    task_reviews = payload.get("task_reviews", [])
    if isinstance(task_reviews, list) and task_reviews:
        return f"実装PR review同期={len(task_reviews)}"
    return ""


def advance_status_command(workspace: str, state_root: str, agents: list[str]) -> list[str]:
    command = workflow_status_command(workspace, state_root, "advance")
    for agent in agents:
        command.extend(("--assign-agent", agent))
    return command


DELIVERED_ASSIGNMENT_IDS: set[str] = set()


SAFE_PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def orch_provider_pane(provider: str, workspace: str) -> str | None:
    """The one idle @orch bot pane of this provider in this workspace (None if busy, dialog open, or unclear)."""
    found = orch_provider_panes(provider, workspace)
    if len(found) != 1 or classify(*found[0]) != "idle":
        return None
    return found[0][0]


def orch_provider_panes(provider: str, workspace: str) -> list[tuple[str, str]]:
    """(pane_id, title) of every @orch bot pane of this provider in this workspace."""
    scope = Path(workspace).expanduser().resolve()
    fmt = "#{pane_id}\t#{@aw_role}\t#{@aw_provider}\t#{pane_current_path}\t#{pane_title}"
    found = []
    for line in run("tmux", "list-panes", "-a", "-F", fmt).splitlines():
        parts = line.split("\t", 4)
        if len(parts) != 5 or parts[1] != "provider":
            continue
        pane_id, _role, label, current_path, title = parts
        if label.split()[-1:] != [provider] or not current_path:
            continue
        path = Path(current_path).resolve()
        if path != scope and scope not in path.parents:
            continue
        found.append((pane_id, title))
    return found


SUMMARY_FIELDS = (("background", "背景"), ("problem", "課題"), ("desired_outcome", "ねらい"), ("users", "利用者"),
                  ("scope", "範囲"), ("non_goals", "やらないこと"), ("constraints", "制約"),
                  ("acceptance_criteria", "完了条件"), ("assumptions", "前提"), ("risk_level", "risk"))


def requirement_summary_text(spec: dict) -> str:
    """The requirement summary the person confirms, as readable lines (lists become bullets)."""
    lines = ["要件のまとめ（この内容で確定してよいか）"]
    for key, name in SUMMARY_FIELDS:
        value = spec.get(key)
        if not value:
            continue
        if isinstance(value, list):
            lines.append(f"■ {name}")
            lines += [f"  - {item}" for item in value if str(item).strip()]
        else:
            lines.append(f"■ {name}: {value}")
    return "\n".join(lines) if len(lines) > 1 else "要件の確認（まとめが空です。@orch status で確認）"


def answer_pane_targets(root: Path, workspace: str) -> list[dict]:
    """Interviews waiting for the person, each with the one @orch bot pane to answer in."""
    from agent_workflow.monitor_data import interview_run_records
    targets = []
    for record in interview_run_records(root):
        if record.get("state") not in {"awaiting_answer", "awaiting_confirmation"}:
            continue
        provider = record.get("actor")
        if not isinstance(provider, str) or not SAFE_PROVIDER.fullmatch(provider):
            continue
        panes = orch_provider_panes(provider, workspace)
        from agent_workflow.monitor_data import first_unanswered_question
        spec = record.get("spec") if isinstance(record.get("spec"), dict) else {}
        label = (first_unanswered_question(record) if record.get("state") == "awaiting_answer"
                 else requirement_summary_text(spec))
        targets.append({"run_id": record["run_id"], "provider": provider,
                        "pane_id": panes[0][0] if len(panes) == 1 else None,
                        "question": label, "label": short_text(label or record["run_id"], 60)})
    targets += decision_task_targets(root)
    return targets


def decision_task_targets(root: Path) -> list[dict]:
    """Tasks stopped for a person's decision: answered here, recorded straight into the task (no pane)."""
    from agent_workflow.task_lifecycle import task_waits_for_decision
    from agent_workflow.status import SAFE_ID, read_object
    targets = []
    for path in sorted((root / "tasks").glob("*.json")) if (root / "tasks").is_dir() else []:
        try:
            task = read_object(path, "task")
        except (OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            continue
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not SAFE_ID.fullmatch(task_id) or not task_waits_for_decision(task):
            continue
        lines = [f"作業: {task.get('summary') or task_id}", ""]
        if task.get("blocked_reason"):
            lines += ["止まった理由:", str(task["blocked_reason"]), ""]
        lines += ["agent が残した次にやること（決めることがここに書かれています）:", str(task.get("next_action") or "（なし）"), ""]
        for dep_id in task.get("depends_on") if isinstance(task.get("depends_on"), list) else []:
            # The decision is often written by the task this one waits on (e.g. an audit's residual).
            if not isinstance(dep_id, str) or not SAFE_ID.fullmatch(dep_id):
                continue
            try:
                dep = read_object(root / "tasks" / f"{dep_id}.json", "task")
            except (OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError):
                continue
            if dep.get("next_action"):
                lines += [f"前の task（{dep_id}）が残したこと:", str(dep["next_action"]), ""]
        lines += [
                  "判断を入力すると task に記録され、止めた印が外れて bot が agent に割り当てます。"]
        targets.append({"task_id": task_id, "provider": "判断待ち", "pane_id": None,
                        "question": "\n".join(lines), "label": short_text(task.get("summary") or task_id, 60)})
    return targets


ANSWER_TIMEOUT = 180.0   # the monitor loop (tick, assignment) waits while the answer box is open


def parse_answer_keys(data: str, text: str) -> tuple[str, str | None, str]:
    """Feed raw terminal input to the answer box.

    Returns (text, result, rest): result is "send", "cancel" or None (keep typing); rest is an
    unfinished escape sequence to prepend to the next read. Bracketed paste keeps newlines.
    """
    i = 0
    while i < len(data):
        if data.startswith("\x1b[200~", i):                 # pasted text, newlines included
            end = data.find("\x1b[201~", i + 6)
            if end < 0:
                return text, None, data[i:]
            pasted = data[i + 6:end].replace("\r\n", "\n").replace("\r", "\n")   # terminals paste lines with \r
            text += "".join(ch for ch in pasted if ch == "\n" or ch.isprintable())
            i = end + 6
            continue
        char = data[i]
        if char == "\x1b":
            if i + 1 >= len(data):
                return text, None, data[i:]                   # maybe Esc alone: decided by the caller
            if data[i + 1] in "[O":                           # arrow keys etc.: skip the whole sequence
                j = i + 2
                while j < len(data) and not ("@" <= data[j] <= "~"):
                    j += 1
                if j >= len(data):
                    return text, None, data[i:]
                i = j + 1
                continue
            return text, "cancel", ""
        if char in "\r\n":
            return text, "send", ""
        if char in "\x7f\x08":
            text = text[:-1]
        elif char.isprintable():
            text += char
        i += 1
    return text, None, ""


def read_answer_line(fd: int, header: list[str], *, timeout: float = ANSWER_TIMEOUT) -> str | None:
    """The answer typed in the monitor: Enter returns it, Esc / Ctrl-C / timeout return None."""
    text, rest = "", ""
    sys.stdout.write("\033[?2004h")                         # bracketed paste only while the box is open
    try:
        while True:
            shown = text.replace("\n", " ⏎ ")
            sys.stdout.write("\033[H\033[J" + "\n".join(header) + "\n\n回答> " + shown)
            sys.stdout.flush()
            # An unfinished sequence that gets no more bytes soon is the person's Esc: cancel.
            ready, _, _ = select.select([fd], [], [], 0.1 if rest else timeout)
            if not ready:
                return None
            data = rest + os.read(fd, 4096).decode(errors="ignore")
            text, result, rest = parse_answer_keys(data, text)
            if result == "cancel":
                return None
            if result == "send":
                return text.strip()
    except KeyboardInterrupt:
        return None
    finally:
        sys.stdout.write("\033[?2004l")
        sys.stdout.flush()
        while select.select([fd], [], [], 0)[0]:              # leftover keys must not reach the monitor
            if not os.read(fd, 4096):
                break


def answer_question_in_monitor(fd: int, workspace: str) -> str:
    """o key: show the waiting question here, type the answer, Enter sends it to the @orch bot pane, Esc returns."""
    targets = answer_pane_targets(state_root(), workspace)
    if not targets:
        return "回答待ちの質問はありません"
    if len(targets) == 1:
        selected = targets[0]
    else:
        lines = ["どの質問に答えますか", "番号で選ぶ、Esc で monitor に戻る。"]
        lines += [f" {index}. {item['label']}（{item['provider']}）" for index, item in enumerate(targets[:9], 1)]
        sys.stdout.write("\033[H\033[J" + "\n".join(lines) + "\n")
        sys.stdout.flush()
        ready, _, _ = select.select([fd], [], [], 60)
        key = os.read(fd, 32).decode(errors="ignore").strip() if ready else ""
        if len(key) != 1 or key not in "123456789" or int(key) > len(targets[:9]):
            return "回答を取消"
        selected = targets[int(key) - 1]
    if not selected.get("task_id") and not selected["pane_id"]:
        return f"{selected['provider']} の @orch bot pane が 1 つに決まらないため回答できません（tmux の pane を確認）"
    from agent_workflow.monitor_data import CONTROL_CHARS
    columns = shutil.get_terminal_size((120, 24)).columns
    width = max(20, columns - 2)
    header = ([f"判断待ちの task: {selected['task_id']}（Enter で記録して再開、Esc で monitor に戻る、貼り付け可）", ""]
              if selected.get("task_id") else
              [f"{selected['provider']} の @orch bot からの質問（Enter で送信、Esc で monitor に戻る、貼り付け可）", ""])
    for raw_line in str(selected.get("question") or selected["label"]).splitlines():
        line = CONTROL_CHARS.sub("", raw_line)               # the question comes from a record: no terminal control
        header += [line[i:i + width] for i in range(0, len(line), width)] or [""]
    rows = shutil.get_terminal_size((120, 24)).lines
    if len(header) > rows - 4:                               # keep the input line on screen
        header = header[:max(3, rows - 5)] + [f"…（あと {len(header) - max(3, rows - 5)} 行。pane を大きくすると全部見えます）"]
    answer = read_answer_line(fd, header)
    if not answer:
        return "回答を取消（何も送っていません）"
    if selected.get("task_id"):
        from agent_workflow.status import decide_waiting_task
        try:
            decide_waiting_task(state_root(), selected["task_id"], answer)
        except (OSError, ValueError, TimeoutError) as exc:
            return f"記録できませんでした: {short_text(str(exc), 120)}（入力: {short_text(answer, 60)}）"
        return f"判断を記録しました。{selected['task_id']} は bot が agent に割り当てます"
    try:
        with pane_send_lock(timeout=2.0):
            pane_id = orch_provider_pane(selected["provider"], workspace)   # only an idle, unique pane
            if not pane_id:
                return (f"{selected['provider']} の bot が作業中か画面が開いているため未送信。"
                        f"少し待って o で再送してください（入力: {short_text(answer, 60)}）")
            ok, detail = send_prompt_to_pane(pane_id, f"（interview {selected['run_id']} への回答）{answer}")
    except TimeoutError:
        return f"他の monitor が送信中のため未送信。もう一度 o を押してください（入力: {short_text(answer, 60)}）"
    return (f"回答を {selected['provider']} の bot に送りました" if ok
            else f"送信に失敗: {short_text(detail, 120)}")


def interview_reconcile_prompt(run_id: str, at: str) -> str:
    return (f"@orch interview run {run_id} の最後の人のメッセージ（id {at}）は、まだ回答記録に照合されていません。"
            "回答記録と照合し、要件が足りていれば summary を出し、足りなければ次の質問を 1 つだけ出してください。"
            "（monitor の bot が自動で送りました）")


def deliver_interview_reconciliation(workspace: str, state_root: str | None) -> list[str]:
    """Ask the run's @orch bot to reconcile a human message left unanswered, once per message."""
    from agent_workflow import orch_tick
    from agent_workflow.monitor_data import (interview_answer_needs_reconciliation, interview_run_records,
                                             last_human_message_at)
    from agent_workflow.status import assignment_lock, atomic_write, read_object, state_root as resolve_root
    root = resolve_root(Path(workspace).expanduser().resolve(), state_root or None)
    if orch_tick.automation_disabled(root):
        return []

    def pending(record: dict) -> str:
        at = last_human_message_at(record)
        ok = (interview_answer_needs_reconciliation(record) and at and record.get("reconcile_requested_for") != at
              and isinstance(record.get("actor"), str) and SAFE_PROVIDER.fullmatch(record["actor"]))
        return at if ok else ""

    sent = []
    for record in interview_run_records(root):
        if not pending(record):
            continue
        run_id = record["run_id"]  # SAFE_ID-checked by interview_run_records
        path = root / "orchestrator/runs" / f"{run_id}.json"
        with pane_send_lock(timeout=2.0):
            try:  # re-read under the lock: another monitor may have sent it already
                fresh = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            at = pending(fresh) if isinstance(fresh, dict) and fresh.get("run_id") == run_id else ""
            if not at:
                continue
            pane_id = orch_provider_pane(fresh["actor"], workspace)
            if not pane_id:
                continue  # no single idle bot pane (busy, dialog open, or unclear): stays on the person's list
            ok, _detail = send_prompt_to_pane(pane_id, interview_reconcile_prompt(run_id, at))
            if not ok:
                continue
            with assignment_lock(root):  # add the flag to the latest record, not to our snapshot
                try:
                    latest = read_object(path, "run")
                except (OSError, ValueError, TypeError):
                    continue  # the run disappeared or broke after the send
                latest["reconcile_requested_for"] = at
                latest["reconcile_requested_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
                atomic_write(path, latest)
        sent.append(run_id)
    return sent


def deliver_assignment_events(workspace: str, state_root: str, agents: list[str],
                              panes: dict[str, list[tuple[str, str, str]]] | None = None) -> None:
    if not agents:
        return
    panes = panes if panes is not None else agent_pane_states()
    try:
        delay = float(os.environ.get("AGENT_WORKFLOW_ASSIGNMENT_SEND_DELAY", "0.3"))
    except ValueError:
        delay = 0.3
    if not math.isfinite(delay) or delay < 0:
        delay = 0.3
    delay = min(delay, 2.0)
    for agent in agents:
        rows = panes.get(agent, [])
        if not rows or not any(row[1] == "idle" for row in rows):
            continue
        try:
            with pane_send_lock(timeout=2.0):
                # Poll under the shared lock so two monitor processes cannot read
                # and deliver the same queued assignment concurrently.
                fresh_rows = agent_pane_states().get(agent, [])
                if not any(row[1] == "idle" for row in fresh_rows):
                    continue
                poll = subprocess.run(
                    workflow_status_command(workspace, state_root, "worker-poll", "--agent", agent),
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if poll.returncode != 0:
                    continue
                try:
                    payload = json.loads(poll.stdout)
                except (ValueError, TypeError, json.JSONDecodeError):
                    continue
                events = payload.get("events", []) if isinstance(payload, dict) else []
                if not isinstance(events, list) or not events:
                    continue
                eligible_events = [
                    value for value in events
                    if isinstance(value, dict) and value.get("assignment_id") not in DELIVERED_ASSIGNMENT_IDS
                ]
                if not eligible_events:
                    continue
                event = sorted(
                    eligible_events,
                    key=lambda value: str(value.get("created_at") or ""),
                )[0]
                assignment_id = event.get("assignment_id")
                if not isinstance(assignment_id, str) or not assignment_id:
                    continue
                pane_id = idle_delivery_target(fresh_rows, workspace, event.get("repo_dir"))
                if not pane_id:
                    continue
                buffer_name = f"agent-workflow-{assignment_id}"
                prompt = assignment_prompt(event, workspace, state_root)
                loaded = subprocess.run(
                    ["tmux", "load-buffer", "-b", buffer_name, "-"], input=prompt,
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if loaded.returncode != 0:
                    continue
                pasted = subprocess.run(
                    ["tmux", "paste-buffer", "-p", "-b", buffer_name, "-t", pane_id, "-d"],
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if pasted.returncode != 0:
                    continue
                time.sleep(delay)
                sent = subprocess.run(
                    ["tmux", "send-keys", "-t", pane_id, "C-m"],
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if sent.returncode != 0:
                    subprocess.run(
                        ["tmux", "send-keys", "-t", pane_id, "C-c"],
                        capture_output=True, text=True, timeout=5, check=False,
                    )
                    continue
                DELIVERED_ASSIGNMENT_IDS.add(assignment_id)
                marked = subprocess.run(
                    workflow_status_command(
                        workspace, state_root, "worker-delivered", "--agent", agent,
                        "--assignment-id", assignment_id, "--pane-id", pane_id,
                    ),
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if marked.returncode != 0:
                    continue
                acked = subprocess.run(
                    workflow_status_command(
                        workspace, state_root, "worker-poll", "--agent", agent,
                        "--assignment-id", assignment_id, "--ack",
                    ),
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if acked.returncode == 0:
                    DELIVERED_ASSIGNMENT_IDS.discard(assignment_id)
        except TimeoutError:
            continue


def agent_lines(records: list[dict] | None = None, review_lines: list[str] | None = None) -> list[str]:
    """One line per session: "ThinkAI-Agents  1.1 deepseek 待機 · 1.3 codex 作業中"."""
    monitor_pane = os.environ.get("AGENT_WORKFLOW_MONITOR_PANE_ID") or os.environ.get("TMUX_PANE", "")
    children = process_children()
    current_tasks = agent_current_tasks(records=records)
    active_reviewers: set[str] = set()
    for raw_line in review_lines or []:
        line = ANSI.sub("", raw_line)
        if "active reviewers:" in line:
            active_reviewers.update(re.findall(r"\b(?:" + "|".join(map(re.escape, NAMES)) + r")\b", line.split("active reviewers:", 1)[1].split("·", 1)[0].casefold()))
            continue
        # Do not infer activity from truncated reviewer cells or queued text.
        # cross-review/status.py emits the unambiguous active-reviewer marker.
    task_by_agent = {
        agent: ["task未割当" if is_assignment_pending(task) else (task_summary(task, 42) or short_text(task.get("next_action") or task.get("task_id"), 42))]
        for agent, task in current_tasks.items()
    }
    fmt = "#{session_name}\t#{window_index}.#{pane_index}\t#{pane_id}\t#{pane_pid}\t#{pane_title}\t#{@aw_role}\t#{pane_current_command}"
    sessions: dict[str, list[str]] = {}
    pane_count: dict[str, int] = {}
    pane_rows: list[tuple[str, str, str, str, str, str, str]] = []
    for line in run("tmux", "list-panes", "-a", "-F", fmt).splitlines():
        parts = line.split("\t", 6)
        if len(parts) == 5:
            parts.extend(("", ""))
        if len(parts) != 7 or (monitor_pane and parts[2] == monitor_pane) or not parts[3].isdigit():
            continue
        session, index, pane_id, pid, title, role, command = parts
        if role == "monitor":
            continue
        agent = agent_of(int(pid), children, title)
        if role == "orchestrator":
            pane_rows.append((session, index, pane_id, title, agent, role, command))
        elif agent:
            if role != "provider":
                pane_count[agent] = pane_count.get(agent, 0) + 1
            pane_rows.append((session, index, pane_id, title, agent, role, command))
    for session, index, pane_id, title, agent, role, command in pane_rows:
        if role == "orchestrator":
            controller_running = command in {"python", "python3"} or command.startswith(("python.", "python3."))
            state = "稼働中" if controller_running else "確認が必要"
            notice = f" · {truncate_display(WORKFLOW_PIPELINE_NOTICE, 56)}" if WORKFLOW_PIPELINE_NOTICE else ""
            sessions.setdefault(session, []).append(
                f"{DIM}{index}{RESET} orch controller {CYAN + BOLD}{state}{RESET}{notice}"
            )
            continue
        pane_state = classify(pane_id, title)
        label, color = STATES[pane_state]
        if agent in active_reviewers and pane_state != "attention":
            label, color = "レビュー中", CYAN + BOLD
        name = f"orch bot/{agent}" if role == "provider" else agent
        contexts = task_by_agent.get(agent, [])
        if role != "provider" and pane_count.get(agent) == 1 and len(contexts) == 1:
            columns = shutil.get_terminal_size((120, 24)).columns if sys.stdout.isatty() else 0
            context_budget = max(8, (columns - 24 * max(1, len(pane_rows))) // max(1, len(pane_rows)))
            context = f" {DIM}· {truncate_display(contexts[0], context_budget)}{RESET}"
        else:
            context = ""
        sessions.setdefault(session, []).append(f"{DIM}{index}{RESET} {name} {color}{label}{RESET}{context}")
    if not sessions:
        return [f"  {DIM}AI エージェントの pane がありません{RESET}"]
    columns = shutil.get_terminal_size((120, 24)).columns
    output = []
    for session, cells in sessions.items():
        line = f"  {session}  " + " · ".join(cells)
        plain = ANSI.sub("", line)
        output.append(truncate_ansi(line, columns) if display_width(plain) > columns else line)
    return output


class ReviewStatus:
    """cross-review/status.sh, run in the background so gh never blocks the board."""

    def __init__(self, interval: float, busy_interval: float):
        self.interval = interval
        self.busy_interval = busy_interval
        self.lines: list[str] = [f"{DIM}cross-review: 読み込み中…{RESET}"]
        self.updated = 0.0
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.force_refresh = False
        self.once = interval >= 1e9
        if CROSS_REVIEW_STATUS.is_file():
            threading.Thread(target=self.loop, daemon=True).start()
        else:
            self.lines = []

    def refresh_once(self, force: bool = False) -> float:
        """Refresh from the shared snapshot or poll once; return seconds until next check."""
        snapshot = read_review_snapshot()
        if snapshot and not force:
            lines, updated = snapshot
            busy = any("IN REVIEW" in ANSI.sub("", line) for line in lines[1:])
            interval = min(self.busy_interval, self.interval) if busy else self.interval
            age = max(0.0, time.time() - updated)
            if age < interval:
                with self.lock:
                    self.lines, self.updated = lines, updated
                return max(0.05, interval - age)
        try:
            with review_poll_lock() as acquired:
                if not acquired:
                    if snapshot and not (force and self.once):
                        lines, updated = snapshot
                        with self.lock:
                            self.lines, self.updated = lines, updated
                    return 0.5 if self.once else 1.0
                # Recheck under the lock: another monitor may have finished
                # between our initial snapshot read and acquiring the lock.
                cached = read_review_snapshot()
                if cached and not force:
                    lines, updated = cached
                    busy = any("IN REVIEW" in ANSI.sub("", line) for line in lines[1:])
                    interval = min(self.busy_interval, self.interval) if busy else self.interval
                    age = max(0.0, time.time() - updated)
                    if age < interval:
                        with self.lock:
                            self.lines, self.updated = lines, updated
                        return max(0.05, interval - age)
                env = dict(os.environ, FORCE_COLOR="1", CR_MAX_LINES="100", CR_MAX_WIDTH="0")
                try:
                    res = subprocess.run(["bash", str(CROSS_REVIEW_STATUS)], capture_output=True, text=True,
                                         timeout=120, env=env)
                    lines = (res.stdout or res.stderr).rstrip("\n").splitlines()
                    updated = time.time()
                    if lines:
                        try:
                            write_review_snapshot(lines)
                            updated = review_snapshot_path().stat().st_mtime
                        except OSError:
                            pass
                except (OSError, subprocess.TimeoutExpired) as exc:
                    lines, updated = [f"{RED}cross-review: {exc}{RESET}"], time.time()
        except OSError as exc:
            lines, updated = [f"{RED}cross-review: {exc}{RESET}"], time.time()
        with self.lock:
            self.lines, self.updated = lines, updated
        busy = any("IN REVIEW" in ANSI.sub("", line) for line in lines[1:])
        return min(self.busy_interval, self.interval) if busy else self.interval

    def request_refresh(self) -> None:
        self.force_refresh = True
        self.wake.set()

    def loop(self) -> None:
        while True:
            force = self.force_refresh or self.once
            self.force_refresh = False
            delay = self.refresh_once(force=force)
            self.wake.wait(delay)
            self.wake.clear()

    def render(self) -> list[str]:
        with self.lock:
            if not self.lines:
                return []
            stamp = f"  {DIM}({datetime.fromtimestamp(self.updated):%H:%M:%S} 更新){RESET}" if self.updated else ""
            columns = shutil.get_terminal_size((120, 24)).columns if sys.stdout.isatty() else 0
            if columns and stamp:
                stamp_width = display_width(ANSI.sub("", stamp))
                summary = truncate_ansi(self.lines[0], max(1, columns - stamp_width))
                first = summary + stamp
            else:
                first = self.lines[0] + stamp
                if columns and display_width(ANSI.sub("", first)) > columns:
                    first = truncate_ansi(first, columns)
            return [first, *(truncate_ansi(line, columns) if columns else line for line in self.lines[1:])]


AGENT_ROWS = [1]
ORCHESTRATOR_ROWS = [2]
TASK_ROWS = [1]
FRAME_FIXED_ROWS = 7
SECTION_RULE_ROWS = 1
# cross-review output needs summary + Open + at least one PR row.  The board
# adds its own section header separately, so two rows would hide every PR.
MIN_REVIEW_ROWS = 3
MAX_REVIEW_ROWS = 10
MEDIUM_PANE_ROWS = 40
LAST_TASK_OFFSET = 0
LAST_TASK_MAX_OFFSET = 0


def monitor_end_offset() -> int:
    """Use the active list's scroll range when the wide workflow view is open."""
    return LAST_TASK_MAX_OFFSET if LAST_TASK_MAX_OFFSET else max(0, len(task_records()) - 1)
# GitHub への呼び出しを減らす既定（agent-workflow #260 の計画 S1、2026-12-30）。
# PR 一覧は 10 repo 分を取るので、30 秒ごと（review 中 10 秒）だと 1 時間に 1,200〜3,600 回になる。
DEFAULT_REVIEW_INTERVAL = 60.0
DEFAULT_BUSY_REVIEW_INTERVAL = 30.0
# rate_limit の照会は quota を使わないが、間隔を延ばして 1 行目の表示だけにする
DEFAULT_GH_LIMIT_INTERVAL = 900.0
GH_LIMIT_CACHE: dict[str, object] = {"at": 0.0, "line": "gh: unavailable"}


def gh_limit_line() -> str:
    """Return cached GitHub Core API usage for the monitor's first row."""
    now = time.time()
    try:
        interval = max(1.0, float(os.environ.get("AGENT_WORKFLOW_MONITOR_GH_LIMIT_INTERVAL", str(DEFAULT_GH_LIMIT_INTERVAL))))
    except ValueError:
        interval = DEFAULT_GH_LIMIT_INTERVAL
    if now - float(GH_LIMIT_CACHE.get("at", 0.0)) < interval:
        return str(GH_LIMIT_CACHE.get("line", "gh: unavailable"))
    # gh pr list・view は GraphQL を使うので、core と graphql の両方を出す。remaining・reset は少ないほう
    query = (
        '.resources as $r | (if $r.graphql.remaining < $r.core.remaining then "graphql" else "core" end) as $k'
        ' | "\\($r.core.used)/\\($r.core.limit) graphql \\($r.graphql.used)/\\($r.graphql.limit)'
        ' remaining \\($r[$k].remaining) reset \\($r[$k].reset | strflocaltime(\"%Y-%m-%d %H:%M:%S %Z\"))"'
    )
    try:
        result = subprocess.run(
            ["gh", "api", "rate_limit", "--jq", query],
            capture_output=True, text=True, timeout=2, check=False,
        )
        value = (result.stdout or "").strip().replace("\n", " ")
        line = f"gh: {value}" if result.returncode == 0 and value else "gh: unavailable"
    except (OSError, subprocess.TimeoutExpired):
        line = "gh: unavailable"
    GH_LIMIT_CACHE.update({"at": now, "line": line})
    return line


def color_gh_limit_line(line: str) -> str:
    """Highlight an exhausted GitHub Core API quota without coloring failures."""
    if re.search(r"\bremaining\s+0\b", line):
        return f"{RED}{BOLD}{line}{RESET}"
    return line


def positive_interval(value: float | None, env_name: str, default: float) -> float:
    candidate = value if value is not None else os.environ.get(env_name, default)
    try:
        interval = float(candidate)
    except (TypeError, ValueError):
        return default
    return interval if math.isfinite(interval) and interval > 0 else default
PLAN_WORK_NOTICE = ""
WORKFLOW_PIPELINE_NOTICE = ""
PROMPT_SEND_NOTICE = ""
PROMPT_SEND_NOTICE_AT = 0.0


def decode_monitor_key(keys: str) -> str | None:
    """Normalize one raw monitor key event before single-letter matching."""
    if "\x1b[A" in keys or "\x1bOA" in keys:
        return "up"
    if "\x1b[B" in keys or "\x1bOB" in keys:
        return "down"
    if "\x1b[5~" in keys:
        return "page_up"
    if "\x1b[6~" in keys:
        return "page_down"
    if "\x1b[H" in keys or "\x1bOH" in keys:
        return "home"
    if "\x1b[F" in keys or "\x1bOF" in keys:
        return "end"
    if any(keys.endswith(prefix) for prefix in ("\x1b", "\x1b[", "\x1b[1", "\x1b[5", "\x1b[6", "\x1bO")):
        return "pending"
    if "a" in keys or "A" in keys:
        return "toggle"
    if "i" in keys or "I" in keys:
        return "send_review_prompt"
    if "o" in keys or "O" in keys:
        return "open_answer_pane"
    if "g" in keys:
        return "home"
    if "G" in keys:
        return "end"
    if "j" in keys:
        return "down"
    if "k" in keys:
        return "up"
    return None


def review_lines_free() -> int:
    """Reserve compact board sections plus one safety row before sizing PR review output."""
    rows = os.get_terminal_size().lines if sys.stdout.isatty() else 40
    return max(MIN_REVIEW_ROWS, rows - FRAME_FIXED_ROWS - AGENT_ROWS[0] - ORCHESTRATOR_ROWS[0] - TASK_ROWS[0])


def recent_done_review_count(lines: list[str]) -> int:
    """Read the count from cross-review's Done heading without changing its output contract."""
    for line in lines:
        match = re.fullmatch(r"\s*Done\s+\(last\s+[\d.]+\s+days\s+·\s*(\d+)\)\s*", ANSI.sub("", line))
        if match:
            return int(match.group(1))
    return 0


def preferred_review_rows(review_count: int, terminal_rows: int, done_count: int = 0) -> int:
    """Reserve open PRs and up to two recent merged/closed rows before optional details."""
    ceiling = terminal_rows // 4 if terminal_rows < MEDIUM_PANE_ROWS else MAX_REVIEW_ROWS
    done_reserve = min(2, max(0, done_count))
    return min(review_count, max(MIN_REVIEW_ROWS, ceiling + done_reserve))


def visual_rows(lines: list[str], width: int) -> int:
    """Count terminal rows after wide lines wrap on the board."""
    width = max(1, width)
    return sum(max(1, math.ceil(display_width(ANSI.sub("", line)) / width)) for line in lines)


def color_workflow_header(line: str) -> str:
    """Make table headers distinct from workflow data rows."""
    if line.startswith("  PLAN "):
        return f"{BOLD}{YELLOW}{line}{RESET}"
    if line.startswith("  TASK "):
        return f"{BOLD}{CYAN}{line}{RESET}"
    return line


def color_human_next_action(line: str) -> str:
    """Make explicit human actions distinct from automatic agent steps."""
    plain = ANSI.sub("", line)
    command_label = "コマンド:"
    if plain.lstrip().startswith(command_label):
        before, marker, command = line.partition(command_label)
        if marker and command.strip():
            return f"{before}{YELLOW}{BOLD}{marker}{RESET}{MAGENTA}{BOLD}{command}{RESET}"
    if ("人:" in plain or "人が" in plain or "人の操作:" in plain
            or "入力文・" in plain or plain.lstrip().startswith("コマンド:")):
        return f"{YELLOW}{BOLD}{line}{RESET}"
    return line


def color_human_command_tail(line: str) -> str:
    """Highlight a runnable command embedded in a human-attention detail."""
    match = re.search(
        r"(?<![\w-])(?:@orch\s+(?:status|summary|task|assign|plan|review)|agent-status)\b(?:\s+.*)?$",
        line,
    )
    if not match:
        return line
    return f"{line[:match.start()]}{MAGENTA}{BOLD}{line[match.start():]}{RESET}"


def color_workflow_warning(line: str) -> str:
    return f"{RED}{BOLD}{line}{RESET}" if "⚠ WARNING" in ANSI.sub("", line) else line


def color_pipeline_line(line: str) -> str:
    if line.startswith("  Active / Pending"):
        return f"{MAGENTA}{BOLD}{line}{RESET}"
    if line.startswith("  Recent Pipeline Events"):
        return f"{MAGENTA}{BOLD}{line}{RESET}"
    if not line.startswith("  pipeline:"):
        return line
    prefix, separator, body = line[len("  pipeline:"):].partition("  ")
    if not separator:
        return line
    for tag, color in (("Interview:", YELLOW + BOLD), ("PlanReview", YELLOW + BOLD),
                       ("Assigned", CYAN + BOLD), ("Queue", RED + BOLD), ("Plan ", YELLOW + BOLD)):
        if body.startswith(tag):
            return f"  pipeline: {prefix}  {color}{tag}{RESET}{body[len(tag):]}"
    return line


def color_workflow_flow(line: str) -> str:
    """Color completed workflow stages and blink only the next transition."""
    marker = "  FLOW "
    if line.startswith(marker):
        prefix, flow = "", line[len(marker):]
    elif " | FLOW " in line:
        prefix, flow = line.split(" | FLOW ", 1)
        marker = " | FLOW "
    else:
        return line
    stages = flow.split(WORKFLOW_SEPARATOR)
    completed = [
        any(token in stage for token in ("[confirmed]", "[clarified]", "[approved]", "[done]"))
        or (stage.startswith("provider[") and "/done]" in stage)
        for stage in stages
    ]
    current = next((index for index, value in enumerate(completed) if not value), len(stages))
    colored: list[str] = []
    for index, stage in enumerate(stages):
        if index < current:
            colored.append(f"{GREEN}{stage}{RESET}")
        elif index == current:
            colored.append(f"{YELLOW}{BOLD}{stage}{RESET}")
        else:
            colored.append(f"{DIM}{stage}{RESET}")
        if index < len(stages) - 1:
            arrow = WORKFLOW_SEPARATOR
            if index == current:
                arrow = f"{BLINK}{YELLOW}{arrow}{RESET}"
            colored.append(arrow)
    return f"{prefix}{marker}{''.join(colored)}"


def section_rule(width: int) -> str:
    """Return a one-row separator between the board's major sections."""
    return f"{DIM}{'─' * max(1, width)}{RESET}"


def color_workflow_list_line(line: str) -> str:
    """Emphasize the badge, current stage, and the human's next action/command."""
    if line.startswith("    → ") or line.startswith("      詳細:"):
        return color_human_command_tail(f"{YELLOW}{BOLD}{line}{RESET}" if line.startswith("    → ") else line)
    color = (YELLOW + BOLD if line.startswith("あなたの番") else CYAN if line.startswith("進行中")
             else GREEN if line.startswith("完了") else DIM if line.startswith("待ち") else "")
    if not color:
        return line
    badge, separator, remainder = line.partition("  ")
    remainder = re.sub(r"\[([^\]]+)\]", lambda m: f"{YELLOW}{BOLD}[{m.group(1)}]{RESET}", remainder) \
        if "›" in remainder else re.sub(r"([①②③④⑤⑥]\S+)", f"{BOLD}\\1{RESET}", remainder, count=1)
    styled = f"{color}{badge}{RESET}{separator}{remainder}"
    if "あなた: " in styled:
        before, marker, after = styled.rpartition("あなた: ")
        styled = f"{before}{YELLOW}{BOLD}{marker}{after}{RESET}"
    return styled


def concurrent_workflow_frame(reviews: ReviewStatus, records: list[dict], agents: list[str],
                              review_lines: list[str], plans: list[dict], requirements: list[dict],
                              rows: int, columns: int, task_view_all: bool, task_offset: int) -> str:
    """Give concurrent workflows one row each while retaining the PR board."""
    global LAST_TASK_OFFSET, LAST_TASK_MAX_OFFSET
    review_count = preferred_review_rows(len(review_lines), rows, recent_done_review_count(review_lines))
    fixed = 2 + len(agents) + int(bool(review_lines)) + review_count + 2 + int(bool(PROMPT_SEND_NOTICE))
    auto_assign_enabled = (os.environ.get("AGENT_WORKFLOW_AUTO_ADVANCE", "1") != "0"
                           and bool(os.environ.get("AGENT_WORKFLOW_AUTO_ASSIGN_AGENTS", "").strip())
                           and not (state_root() / "auto-assign.disabled").exists())
    if rows - fixed < 4:                       # short pane: give the table its 4 rows from the review list
        cut = min(review_count, 4 - (rows - fixed))
        review_count -= cut
        fixed -= cut
    list_budget = max(4, rows - fixed)
    runs = interview_run_records(state_root())
    actions = workflow_attention_actions(requirements, plans, records, auto_assign_enabled, runs)
    workflow_lines, max_offset = workflow_list_lines(
        requirements, plans, records, columns, list_budget, task_offset, task_view_all,
        runs, auto_assign_enabled, actions=actions,
    )
    LAST_TASK_OFFSET = min(max(0, task_offset), max_offset)
    LAST_TASK_MAX_OFFSET = max_offset
    provider_lines = [truncate_ansi(f"{BOLD}{CYAN}provider{RESET} {line.lstrip()}", columns) for line in agents]
    view_label = "全task" if task_view_all else "割当・進行中"
    header_line = truncate_ansi(
        f"{DIM}{datetime.now():%H:%M:%S}  a:{view_label}  j/k・↑↓:上下  g/G:端  i:入力文送信  o:質問に回答  r:更新  q:終了  tmux:prefix+L{RESET}", columns,
    )
    styled = [color_workflow_list_line(line) for line in workflow_lines]
    AGENT_ROWS[0] = len(agents)
    ORCHESTRATOR_ROWS[0] = len(workflow_lines)
    TASK_ROWS[0] = 0
    return "\n".join((
        color_gh_limit_line(truncate_display(gh_limit_line(), columns)), header_line,
        *provider_lines,
        *([f"{BOLD}{MAGENTA}PR・コードレビュー{RESET}"] if review_lines else []),
        *review_lines[:review_count], "", section_rule(columns),
        *([truncate_display(f"  {PROMPT_SEND_NOTICE}", columns)] if PROMPT_SEND_NOTICE else []), *styled,
    )[:rows])


# The plan/task board (one table) is used from this size; below it the compact legacy layout.
# It used to need 160x32, so a freshly opened monitor (board pane a little shorter) showed the old layout
# until the review-live pane was resized.
BOARD_MIN_COLUMNS = 100
BOARD_MIN_ROWS = 16


def frame(reviews: ReviewStatus, task_view_all: bool = False, task_offset: int = 0) -> str:
    global LAST_TASK_OFFSET, LAST_TASK_MAX_OFFSET, PROMPT_SEND_NOTICE, PROMPT_SEND_NOTICE_AT
    if PROMPT_SEND_NOTICE and time.time() - PROMPT_SEND_NOTICE_AT > 20:
        PROMPT_SEND_NOTICE = ""
        PROMPT_SEND_NOTICE_AT = 0.0
    records = task_records()
    review_lines = reviews.render()
    agents = agent_lines(records, review_lines)
    terminal_rows = os.get_terminal_size().lines if sys.stdout.isatty() else 40
    terminal_columns = os.get_terminal_size().columns if sys.stdout.isatty() else 120
    if terminal_columns >= BOARD_MIN_COLUMNS and terminal_rows >= BOARD_MIN_ROWS:
        plans = state_records("plans")
        if plans:
            return concurrent_workflow_frame(
                reviews, records, agents, review_lines, plans, state_records("requirements"),
                terminal_rows, terminal_columns, task_view_all, task_offset,
            )
    LAST_TASK_MAX_OFFSET = 0
    show_workflow_headers = terminal_columns >= 120 and terminal_rows >= 28
    plan_records = state_records("plans")
    requirement_records = state_records("requirements")
    show_workflow_flow = not task_view_all and terminal_rows >= 28 and terminal_columns >= 112 and any(plan.get("status") in {"draft", "approved"} for plan in plan_records)
    show_section_rules = terminal_rows >= 24
    notice = PLAN_WORK_NOTICE
    # Cross-review is the primary operator surface: reserve every fetched row
    # (up to the board maximum) before allocating optional task detail rows.
    review_target = preferred_review_rows(len(review_lines), terminal_rows, recent_done_review_count(review_lines))
    # On tiny panes keep the plan action and PR row before task detail.
    task_capacity = task_display_count(records, task_view_all, task_view_all, task_view_all)
    # Wide panes render task details in the plan artifact table; narrow panes
    # retain the scrollable task fallback so no task disappears.
    task_target = 0 if show_workflow_flow else min(7, max(2, terminal_rows // 5))
    if not show_workflow_flow and terminal_rows >= 20:
        task_target = min(task_target, task_capacity + bool(task_capacity))
    section_rule_budget = SECTION_RULE_ROWS + int(show_section_rules) + 2
    orchestrator_minimum = 4 if terminal_rows < 20 else 2
    compact_safety = int(terminal_rows <= 24)
    max_orchestrator_rows = max(orchestrator_minimum, terminal_rows - FRAME_FIXED_ROWS - section_rule_budget - compact_safety - len(agents) - review_target - task_target - bool(notice))
    visible_plan_actions = [
        plan_user_action(plan, records)
        for plan in sorted(plan_records, key=lambda item: str(item.get("plan_id", "")))
        if plan.get("status") in {"draft", "approved"}
        and plan_user_action(plan, records)
    ]
    visible_plan_count = len(visible_plan_actions)
    unassigned_count = sum(1 for record in records if is_pipeline_unassigned(record))
    header_count = int(show_workflow_headers and visible_plan_count > 0) + int(show_workflow_headers and unassigned_count > 0)
    artifact_plan = workflow_selected_plan(plan_records, records)
    artifact_task_count = len(workflow_artifact_tasks(artifact_plan.get("plan_id"), records)) if show_workflow_flow and artifact_plan.get("plan_id") else 0
    if show_workflow_flow:
        task_offset = min(max(0, task_offset), max(0, artifact_task_count - 4))
    flow_rows = (1 + len(workflow_artifact_lines(state_records("requirements"), plan_records, records, max_tasks=4, task_offset=task_offset))) if show_workflow_flow else 0
    available_without_pipeline = max(0, max_orchestrator_rows - 3 - flow_rows - header_count)
    # Compact panes keep plan actions ahead of unassigned detail rows.
    plan_budget = max(0, available_without_pipeline - (1 if unassigned_count and terminal_rows >= 24 else 0))
    if terminal_rows < 24 and any(plan_action_command(action) for action in visible_plan_actions):
        plan_budget = max(plan_budget, 2)
    def plan_rows(with_guidance: bool) -> tuple[int, int]:
        count = 0
        used = 0
        for action in visible_plan_actions[:4]:
            command = plan_action_command(action)
            cost = 1 + (visual_rows([f"  コマンド: {command}"], terminal_columns) if command else 0)
            cost += int(with_guidance and bool(plan_guidance(action)))
            omission = int(visible_plan_count > count + 1)
            if used + cost + omission > plan_budget:
                break
            count += 1
            used += cost
        return count, used + int(visible_plan_count > count)

    max_plan_details, rendered_plan_rows = plan_rows(True)
    include_guidance = True
    if visible_plan_count and not max_plan_details:
        max_plan_details, rendered_plan_rows = plan_rows(False)
        include_guidance = False
    remaining_after_plans = max(0, available_without_pipeline - rendered_plan_rows)
    pipeline_reserve = 1 if unassigned_count and terminal_rows >= 24 else 0
    pipeline_capacity = min(8, max(0, remaining_after_plans - pipeline_reserve)) if terminal_rows >= 24 and terminal_columns >= 100 else 0
    pipeline_details = workflow_pipeline_lines(state_root(), requirement_records, plan_records, records,
                                               pipeline_capacity, width=terminal_columns)
    pipeline_rows = visual_rows(pipeline_details, terminal_columns)
    remaining_orchestrator_rows = max(0, remaining_after_plans - pipeline_rows)
    max_unassigned = min(4, unassigned_count, max(0, remaining_orchestrator_rows - (1 if unassigned_count else 0)))
    orchestrator = format_orchestrator_lines(records=records, max_unassigned=max_unassigned,
                                            max_plan_details=max_plan_details, include_guidance=include_guidance,
                                            show_headers=show_workflow_headers, include_flow=show_workflow_flow,
                                            task_offset=task_offset, max_artifact_tasks=4,
                                            requirements=requirement_records, plan_records=plan_records,
                                            pipeline_lines=pipeline_details)
    orchestrator = [color_workflow_flow(line) for line in orchestrator]
    orchestrator_rows = visual_rows(orchestrator, terminal_columns) + bool(notice)
    task_budget = terminal_rows - FRAME_FIXED_ROWS - len(agents) - orchestrator_rows - review_target
    # format_task_lines may append one omission row after the visible task rows.
    task_rows = max(0, min(8, task_budget - int(task_capacity > task_budget) - int(terminal_rows <= 24)))
    if not show_workflow_flow:
        task_offset = min(max(0, task_offset), max(0, task_display_count(records, task_view_all, task_view_all, task_view_all) - max(1, task_rows)))
    LAST_TASK_OFFSET = task_offset
    tasks = [] if show_workflow_flow else format_task_lines(
        max_rows=task_rows, records=records, include_unassigned=task_view_all,
        include_pending=task_view_all, offset=task_offset, include_review_status=False,
        include_completed=task_view_all,
    )
    if tasks:
        tasks = color_task_lines(tasks, records, task_view_all, task_view_all, task_offset, task_view_all)
    review_budget = max(0, terminal_rows - FRAME_FIXED_ROWS - len(agents) - orchestrator_rows - len(tasks))
    # The PR list is the monitor's primary status surface.  On a short pane,
    # drop task detail rows before allowing the cross-review list to vanish.
    if review_budget < MIN_REVIEW_ROWS and tasks:
        tasks = tasks[:max(0, len(tasks) - (MIN_REVIEW_ROWS - review_budget))]
        review_budget = max(0, terminal_rows - FRAME_FIXED_ROWS - len(agents) - orchestrator_rows - len(tasks))
    # review_target reserves space while sizing the plan/task sections; return
    # unused rows to review when the rest of the board does not need them.
    review_budget = max(MIN_REVIEW_ROWS, review_budget)
    review_lines = review_lines[:review_budget]
    raw_plan_details = [
        line for line in orchestrator[2:]
        if line.startswith(("  FLOW ", "  ⚠ WARNING", "  人の操作:", "  対象", "  -        ", "  artifact ", "  現在:", "  stale:", "  計画 ", "  PLAN ", "  コマンド:", "  案内:", "  入力:", "  Active / Pending", "  pipeline:", "  Recent Pipeline Events", "  event:")) or re.fullmatch(r"  … 他 \d+ 計画", line)
    ]
    plan_details = [color_pipeline_line(color_workflow_warning(color_human_next_action(color_workflow_header(line)))) for line in raw_plan_details]
    implementation_details = [
        color_workflow_header(line) if line.startswith("  TASK ") else line
        for line in orchestrator[2:] if line not in raw_plan_details
    ]
    AGENT_ROWS[0] = len(agents)
    ORCHESTRATOR_ROWS[0] = orchestrator_rows
    TASK_ROWS[0] = len(tasks)
    header = [f"{BOLD}{MAGENTA}PR・コードレビュー{RESET}"] if review_lines else []
    columns = shutil.get_terminal_size((120, 24)).columns if sys.stdout.isatty() else 0
    provider_lines = [
        truncate_ansi(f"{BOLD}{CYAN}provider{RESET} {line.lstrip()}", columns or 120)
        for line in agents
    ]
    view_label = "全task" if task_view_all else "割当・進行中"
    header_line = f"{DIM}{datetime.now():%H:%M:%S}  a:{view_label}  j/k・↑↓:上下  g/G:端  i:入力文送信  o:質問に回答  r:更新  q:終了  tmux:prefix+L{RESET}"
    if columns:
        header_line = truncate_ansi(header_line, columns)
    running_count = sum(1 for record in records if record.get("state") not in {"done", "stale"}
                        and record.get("task_status") != "done"
                        and (record.get("state") == "busy" or record.get("task_status") == "in_progress"))
    completed_count = sum(1 for record in records if record.get("state") == "done" or record.get("task_status") == "done")
    pipeline_count_label = f" | pipeline (未割当:{unassigned_count} / 実行中:{running_count} / 完了:{completed_count})" if pipeline_details else ""
    plan_heading = truncate_display(f"計画・設計 | plan / review / 次{pipeline_count_label}", terminal_columns)
    task_summary_lines = [] if pipeline_details else [orchestrator[1]]
    output = [
        color_gh_limit_line(truncate_display(gh_limit_line(), terminal_columns)),
        header_line,
        *provider_lines,
        *header,
        *review_lines,
        "",
        *([section_rule(terminal_columns)] if show_section_rules else []),
        f"{BOLD}{MAGENTA}{plan_heading}{RESET}",
        *([truncate_display(f"  {PROMPT_SEND_NOTICE}", terminal_columns)] if PROMPT_SEND_NOTICE else []),
        *orchestrator[:1],
        *([truncate_display(f"  計画task {notice}", terminal_columns)] if notice else []),
        *plan_details,
        *(task_summary_lines if show_workflow_flow else (
            [f"{BOLD}{CYAN}TASK | task / agent / state / 次{RESET}",
             *task_summary_lines, *implementation_details, *tasks]
            if terminal_rows >= 20 and (task_capacity > 0 or any(line.startswith("  割当・進行中taskなし") for line in tasks)) and task_rows >= 2
            else [*task_summary_lines, *implementation_details]
        )),
    ]
    # The final guard protects against wrapped/optional rows added by future
    # sections; the tail is task detail, so the current/plan/review rows remain.
    return "\n".join(output[:terminal_rows])


def main() -> int:
    global PROMPT_SEND_NOTICE, PROMPT_SEND_NOTICE_AT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--interval", type=float, default=3.0, help="agent refresh seconds (default 3)")
    ap.add_argument("--review-interval", type=float, default=None, help="cross-review refresh seconds (default: AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL or 60)")
    ap.add_argument("--busy-review-interval", type=float, default=None, help="cross-review refresh seconds while a review is running (default: AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL or 30)")
    ap.add_argument("--once", action="store_true", help="print once and exit")
    args = ap.parse_args()

    workflow_workspace = os.environ.get("AGENT_WORKFLOW_WORKSPACE", os.getcwd())
    workflow_state_root = os.environ.get("AGENT_WORKFLOW_STATE_ROOT", "")
    auto_advance = os.environ.get("AGENT_WORKFLOW_AUTO_ADVANCE", "1") != "0"
    # Same resolution as the controller: auto-assign.disabled, env, AGENTS_YAML, workspace / bundled agents.yaml
    from agent_workflow.orchestrator_queue import resolve_auto_assign_agents
    from agent_workflow.status import state_root as _resolve_state_root
    try:
        auto_agents = resolve_auto_assign_agents(
            _resolve_state_root(Path(workflow_workspace).expanduser().resolve(), workflow_state_root or None),
            workflow_workspace)
    except (OSError, ValueError):
        auto_agents = []
    auto_notify_assignments = os.environ.get("AGENT_WORKFLOW_AUTO_NOTIFY_ASSIGNMENTS", "1") != "0"

    advance_lock = threading.Lock()

    def advance_merged_tasks(wait: bool = False) -> None:
        if not auto_advance and not auto_notify_assignments:
            return
        if not advance_lock.acquire(blocking=False):
            return
        def worker() -> None:
            global PLAN_WORK_NOTICE, WORKFLOW_PIPELINE_NOTICE
            try:
                PLAN_WORK_NOTICE = ""
                WORKFLOW_PIPELINE_NOTICE = ""
                # The single kill switch stops everything the monitor would change:
                # tick, assign-ready, assign-plan-work and pane delivery.
                try:
                    from agent_workflow import orch_tick as _kill
                    from agent_workflow.status import state_root as _kill_root
                    stopped = _kill.automation_disabled(_kill_root(
                        Path(workflow_workspace).expanduser().resolve(), workflow_state_root or None))
                    stop_notice = "自動は止めています（automation.disabled）"
                except Exception as exc:  # cannot tell whether automation is stopped: fail closed
                    stopped = True
                    stop_notice = f"止めるスイッチを確かめられないので自動を止めています（{type(exc).__name__}）"
                if stopped:
                    WORKFLOW_PIPELINE_NOTICE = stop_notice
                    return
                panes = agent_pane_states() if auto_advance else {}
                assignment_agents = idle_auto_assign_agents(auto_agents, panes, workflow_workspace)
                controller_drives = False
                if auto_advance:
                    try:
                        from agent_workflow import orch_tick
                        from agent_workflow.status import state_root as resolve_state_root
                        controller_drives = orch_tick.controller_ticking(
                            resolve_state_root(Path(workflow_workspace).expanduser().resolve(), workflow_state_root or None))
                    except (OSError, ValueError, TypeError):
                        controller_drives = False
                    if controller_drives:
                        # S2: the @orch controller runs sweep/advance/pipeline-advance without agents.
                        # Assigning ready tasks needs a free tmux pane, which only the monitor can see.
                        WORKFLOW_PIPELINE_NOTICE = "controller が進めています"
                        if assignment_agents and not orch_tick.automation_disabled(resolve_state_root(
                                Path(workflow_workspace).expanduser().resolve(), workflow_state_root or None)):
                            command = workflow_status_command(workflow_workspace, workflow_state_root, "assign-ready")
                            for agent in assignment_agents:
                                command.extend(("--agent", agent))
                            try:
                                subprocess.run(command, capture_output=True, text=True, timeout=15, check=False)
                            except (OSError, subprocess.TimeoutExpired):
                                pass
                if auto_advance and not controller_drives:
                    # Same lock as the controller's @orch tick (orch_tick.run_tick), so the
                    # two never run sweep/advance/pipeline-advance at the same time.
                    try:
                        from agent_workflow import orch_tick
                        from agent_workflow.status import state_root as resolve_state_root
                        tick = orch_tick.run_tick(
                            Path(workflow_workspace).expanduser().resolve(),
                            resolve_state_root(Path(workflow_workspace).expanduser().resolve(), workflow_state_root or None),
                            state_root=workflow_state_root, agents=assignment_agents, driver="monitor",
                        )
                        if tick.get("skipped") == "locked":
                            WORKFLOW_PIPELINE_NOTICE = "controller が進めています"
                        elif tick.get("skipped") == "automation_disabled":
                            WORKFLOW_PIPELINE_NOTICE = "自動は止めています（automation.disabled）"
                        else:
                            step = tick.get("steps", {}).get("workflow-pipeline-advance", {})
                            WORKFLOW_PIPELINE_NOTICE = workflow_pipeline_notice(subprocess.CompletedProcess(
                                [], step.get("returncode", 1), stdout=tick.get("pipeline_stdout", ""), stderr=""))
                    except (OSError, ValueError, TypeError):
                        WORKFLOW_PIPELINE_NOTICE = "pipeline sync unavailable"
                if auto_advance:
                    # Planning/review work is a separate task. Only a unique idle pane
                    # in this workspace may receive it; implementation tasks keep
                    # their existing plan-approval gate.
                    panes = agent_pane_states()
                    eligible = idle_auto_assign_agents(auto_agents, panes, workflow_workspace)
                    if eligible:
                        command = workflow_status_command(workflow_workspace, workflow_state_root, "assign-plan-work")
                        for agent in eligible:
                            command.extend(("--agent", agent))
                        try:
                            result = subprocess.run(command, capture_output=True, text=True, timeout=15, check=False)
                            if result.returncode != 0:
                                raise ValueError("planning assignment command failed")
                            payload = json.loads(result.stdout)
                            assigned = payload.get("assigned", []) if isinstance(payload, dict) else []
                            waiting = payload.get("waiting", []) if isinstance(payload, dict) else []
                            if assigned:
                                PLAN_WORK_NOTICE = f"割当済み: {assigned[0]['task_id']} → {assigned[0]['agent']}"
                            elif waiting:
                                PLAN_WORK_NOTICE = f"待機: {waiting[0].get('plan_id')} ({waiting[0].get('reason')})"
                            else:
                                PLAN_WORK_NOTICE = ""
                        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
                            PLAN_WORK_NOTICE = "割当確認に失敗"
                if auto_notify_assignments:
                    panes = agent_pane_states()
                    try:
                        deliver_assignment_events(workflow_workspace, workflow_state_root, auto_agents, panes)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                    try:
                        deliver_interview_reconciliation(workflow_workspace, workflow_state_root or None)
                    except (OSError, subprocess.TimeoutExpired, TimeoutError):
                        pass
                    try:
                        resume_restarted_panes(workflow_workspace, workflow_state_root or None)
                    except (OSError, ValueError, subprocess.TimeoutExpired, TimeoutError):
                        pass
            finally:
                advance_lock.release()
        thread = threading.Thread(target=worker, name="auto-advance", daemon=True)
        thread.start()
        if wait:
            thread.join(16)

    if args.once:
        advance_merged_tasks(wait=True)
        reviews = ReviewStatus(interval=1e9, busy_interval=1e9)
        deadline = time.time() + 30
        while not reviews.updated and reviews.lines and time.time() < deadline:
            time.sleep(0.1)
        print(frame(reviews))
        return 0

    review_interval = positive_interval(args.review_interval, "AGENT_WORKFLOW_MONITOR_REVIEW_INTERVAL", DEFAULT_REVIEW_INTERVAL)
    busy_review_interval = positive_interval(args.busy_review_interval, "AGENT_WORKFLOW_MONITOR_BUSY_REVIEW_INTERVAL", DEFAULT_BUSY_REVIEW_INTERVAL)
    reviews = ReviewStatus(review_interval, busy_review_interval)
    task_view_all = False
    task_offset = 0
    key_buffer = ""
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd) if sys.stdin.isatty() else None
    try:
        if saved:
            tty.setcbreak(fd)
        # alternate screen + overwrite in place: clearing with ESC[2J would push every frame into tmux scrollback
        sys.stdout.write("\033[?1049h\033[?25l")
        last_advance = 0.0
        while True:
            if time.time() - last_advance >= review_interval:
                advance_merged_tasks()
                last_advance = time.time()
            body = "\n".join(line + "\033[K" for line in frame(reviews, task_view_all, task_offset).split("\n"))
            task_offset = LAST_TASK_OFFSET
            sys.stdout.write("\033[H" + body + "\033[J")
            sys.stdout.flush()
            shown_review = reviews.updated
            deadline = time.time() + args.interval
            while time.time() < deadline:
                ready, _, _ = select.select([sys.stdin] if saved else [], [], [], 0.2)
                if ready:
                    # os.read, not sys.stdin.read: buffered stdin would keep arrow-key bytes that select can't see
                    keys = key_buffer + os.read(fd, 1024).decode(errors="ignore")
                    key_buffer = ""
                    if "q" in keys or "Q" in keys:
                        return 0
                    action = decode_monitor_key(keys)
                    if action == "pending":
                        key_buffer = keys
                        continue
                    if action == "open_answer_pane":
                        PROMPT_SEND_NOTICE = "回答: " + answer_question_in_monitor(fd, workflow_workspace)
                        PROMPT_SEND_NOTICE_AT = time.time()
                        break
                    if action == "send_review_prompt":
                        base = state_root()
                        PROMPT_SEND_NOTICE = "入力文送信: " + choose_and_send_review_prompt(
                            fd, state_records("plans", base), state_records("requirements", base),
                            task_records(base), workflow_workspace, agent_pane_states(),
                        )
                        PROMPT_SEND_NOTICE_AT = time.time()
                        break
                    if action == "toggle":
                        task_view_all = not task_view_all
                        task_offset = 0
                        break
                    if action == "home":
                        task_offset = 0
                        break
                    if action == "end":
                        task_offset = monitor_end_offset()
                        break
                    if action in {"down", "page_down"}:
                        task_offset += 1
                        break
                    if action in {"up", "page_up"}:
                        task_offset = max(0, task_offset - 1)
                        break
                    if "r" in keys or "R" in keys:
                        reviews.request_refresh()
                        break
                if reviews.updated != shown_review:          # new cross-review result: show it now
                    break
    except KeyboardInterrupt:
        return 0
    finally:
        sys.stdout.write("\033[?25h\033[?1049l")
        if saved:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)


if __name__ == "__main__":
    raise SystemExit(main())
