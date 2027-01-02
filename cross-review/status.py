#!/usr/bin/env python3
"""cross-review status as a GitHub-like PR list. Called by status.sh, which passes the config.

One line per PR, newest first. Open PRs on top:

  WAITING            the current head has no review yet (the next cron pass picks it up)
  IN REVIEW          a review is running now
  CHANGES REQUESTED  a reviewer asked for changes — the author fixes and pushes (then it is WAITING again)
  REVIEWED           reviewed with comments only
  APPROVED           every reviewer approved — merge it on GitHub
  NEEDS YOU          reviewed MAX_ROUNDS times and still changing — automatic review stopped, you decide
  SKIPPED            draft / no-cross-review label / from a fork / author not trusted

When every reviewer said APPROVE but the line is not APPROVED, the reviewers' final word follows the line:
CHANGES REQUESTED (tests✗ / secrets✗ in a report) "→ APPROVED"; NEEDS YOU (the current head was never
reviewed) "→ APPROVED @<sha> (head <sha> not reviewed)" — the approval is for that earlier head only.

Below, PRs merged or closed in the last CROSS_REVIEW_DONE_DAYS days (default 3): as many as fit in
CR_MAX_LINES (the board passes its free height), else CROSS_REVIEW_DONE_MAX (default 15).

With CR_HISTORY="<repo>|<PR>" (status.sh <repo> <PR>): every review round of that PR instead.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_workflow.providers import NAMES, reviewers_for  # noqa: E402
from gh_api_guard import cooldown_reason, cooldown_remaining
from pr_metadata import list_pull_requests, pull_request_metadata

COLOR = not (os.environ.get("NO_COLOR") or os.environ.get("CR_NO_COLOR")) and (
    sys.stdout.isatty() or os.environ.get("FORCE_COLOR"))


def c(code: str) -> str:
    return code if COLOR else ""


RESET, BOLD, DIM = c("\033[0m"), c("\033[1m"), c("\033[2m")
RED, GREEN, YELLOW, CYAN, MAGENTA, PURPLE = (c("\033[31m"), c("\033[32m"), c("\033[33m"), c("\033[36m"),
                                             c("\033[35m"), c("\033[38;5;141m"))
PROVIDER_COLORS = {"claude": CYAN, "codex": GREEN, "deepseek": YELLOW, "gemini": MAGENTA}


def base_color(branch: str) -> str:
    """Use stable semantic colors for common deployment/tenant targets."""
    normalized = branch.casefold()
    if normalized == "main":
        return GREEN
    if "jichikai" in normalized or "tenant" in normalized:
        return MAGENTA
    if "next" in normalized or "release" in normalized or re.search(r"v\d", normalized):
        return YELLOW
    return CYAN

STATES = {  # key: (label, color, icon)
    "needs_you": ("NEEDS YOU", YELLOW + BOLD, "◆"),
    "changes": ("CHANGES REQUESTED", RED + BOLD, "●"),
    "running": ("IN REVIEW", CYAN, "●"),
    "waiting": ("WAITING", YELLOW, "●"),
    "reviewed": ("REVIEWED", MAGENTA, "●"),
    "approved": ("APPROVED", GREEN + BOLD, "●"),
    "skipped": ("SKIPPED", DIM, "○"),
    "merged": ("MERGED", PURPLE, "✓"),
    "closed": ("CLOSED", DIM + RED, "✕"),
}
OPEN_ORDER = ["needs_you", "changes", "running", "waiting", "reviewed", "approved", "skipped"]
ANSI = re.compile(r"\x1b\[[0-9;]*m")


# ── text width (CJK titles are double width) ──────────────────
def width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in ANSI.sub("", s))


def fit(s: str, w: int) -> str:
    if width(s) <= w:
        return s + " " * (w - width(s))
    out, n = "", 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if n + cw > w - 1:
            break
        out, n = out + ch, n + cw
    return out + "…" + " " * (w - n - 1)


def truncate_ansi(s: str, limit: int) -> str:
    """Keep colored review rows inside the monitor terminal width."""
    out, used = [], 0
    for token in re.split(r"(\x1b\[[0-9;]*m)", s):
        if not token:
            continue
        if ANSI.fullmatch(token):
            out.append(token)
            continue
        for ch in token:
            cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
            if used + cw > max(0, limit - 1):
                return "".join(out) + "…" + RESET
            out.append(ch)
            used += cw
    return "".join(out)


def ago(ts: float) -> str:
    s = int(time.time() - ts)
    if s < 60:
        return "now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def parse_time(v: str | None) -> float:
    if not v:
        return 0.0
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ── local review state ───────────────────────────────────────
def running_reviews() -> set[tuple[str, str]]:
    """(repo, pr) of cross-review.sh processes — the script itself, or bash running it."""
    out: set[tuple[str, str]] = set()
    try:
        ps = subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True).stdout
    except OSError:
        return out
    for line in ps.splitlines():
        a = line.split()
        if len(a) >= 3 and a[0].endswith("cross-review.sh") and a[2].isdigit():
            out.add((a[1], a[2]))
        elif len(a) >= 4 and re.search(r"(^|/)bash$", a[0]) and a[1].endswith("cross-review.sh") and a[3].isdigit():
            out.add((a[2], a[3]))
    return out


# cross-review.sh writes "- tests: - exit=0: <cmd> - exit=2: <cmd>" (one "- exit=$rc: $cmd" per command)
TEST_EXIT = re.compile(r"(?:^|\s)-\s+exit=(\d+):")


def pr_cache_path(state_dir: str, repo_name: str, gh_repo: str = "") -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", repo_name)
    safe_repo = re.sub(r"[^A-Za-z0-9._-]", "_", gh_repo) if gh_repo else "unknown"
    return Path(state_dir) / "status-cache" / f"{safe_name}--{safe_repo}.json"


def save_pr_cache(state_dir: str, repo_name: str, gh_repo: str, prs: list[dict]) -> None:
    path = pr_cache_path(state_dir, repo_name, gh_repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    payload = json.dumps({"updated_at": time.time(), "gh_repo": gh_repo, "prs": prs}, ensure_ascii=False)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_pr_cache(state_dir: str, repo_name: str, gh_repo: str,
                  max_age: float = 86400) -> tuple[list[dict], float] | None:
    try:
        payload = json.loads(pr_cache_path(state_dir, repo_name, gh_repo).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("gh_repo") != gh_repo or not isinstance(payload.get("prs"), list):
        return None
    updated_at = payload.get("updated_at")
    if not isinstance(updated_at, (int, float)):
        return None
    if max_age >= 0 and time.time() - float(updated_at) > max_age:
        return None
    return payload["prs"], float(updated_at)


def age_text(seconds: float) -> str:
    if seconds < 3600:
        return f"{seconds / 60:.0f}分前"
    if seconds < 86400:
        return f"{seconds / 3600:.0f}時間前"
    return f"{seconds / 86400:.0f}日前"


def summarize_report(path: Path) -> dict:
    """Verdict, findings by severity and test result from a report cross-review.sh wrote.

    tests_ran: the header's "- tests:" line has at least one "- exit=N: <command>" entry (commands were run).
    tests_failed: one of those entries has a non-zero N. Only the entries' exit fields are read (an
    "exit=1" inside a command does not count) and only the header (before the first "## "), so a
    reviewer quoting a tests line in the review body does not change the mark.
    """
    verdict, sev, tests_failed, sec, author, secrets = "", {"高": 0, "中": 0, "低": 0}, False, "", "", False
    tests_ran = False
    tests_status = "unknown"
    # Reports predating author-test metadata must not be presented as an explicit
    # author decision not to report tests.
    author_tests_status = "unknown"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.search(r"/ author: ([\w-]+) /", line)              # "- head: `…` / author: codex / reviewed: …"
        if m and not author:
            author = m.group(1)
        if line.startswith("## "):
            sec = line[3:].strip()
            continue
        if not sec and line.startswith("- tests:"):
            test_summary = line[len("- tests:"):]
            codes = [int(c) for c in TEST_EXIT.findall(test_summary)]
            tests_ran = tests_ran or bool(codes)
            tests_failed = tests_failed or any(codes)
            if codes:
                tests_status = "failed" if tests_failed else "partial" if "- skip:" in test_summary else "passed"
            elif "テスト設定なし" in test_summary:
                tests_status = "not_configured"
            elif "テストは実行していない" in test_summary:
                tests_status = "not_run"
            elif "- skip:" in test_summary:
                tests_status = "skipped"
        if not sec and line.startswith("- author-tests:"):
            author_tests_status = line.split(":", 1)[1].strip()
        if re.match(r"- secrets: [1-9]\d* found", line):
            secrets = True
        if sec == "判定" and not verdict and line.strip():
            m = re.search(r"[A-Z_]{4,}", line)
            verdict = m.group(0) if m else line.split()[0]
        m = re.match(r"- \[(高|中|低)\]", line)
        if sec == "指摘" and m:
            sev[m.group(1)] += 1
    return {"verdict": verdict or "?", "sev": sev, "tests_failed": tests_failed, "tests_ran": tests_ran,
            "tests_status": tests_status, "author_tests_status": author_tests_status,
            "author": author, "secrets": secrets}


def mmss(sec: float) -> str:
    sec = int(max(sec, 0))
    return f"{sec // 60}:{sec % 60:02d}"


def short_cmd(cmd: str) -> str:
    m = re.match(r"""^/bin/(?:ba)?sh -lc ['"](.*)['"]$""", cmd.strip())
    return (m.group(1) if m else cmd).strip()


def last_action(events: Path) -> tuple[str, int]:
    """(what the reviewer did last, number of tool steps) from a claude stream-json or codex --json file."""
    last, steps = "starting", 0
    for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "assistant":                                  # claude
            for part in (e.get("message") or {}).get("content") or []:
                if part.get("type") == "tool_use":
                    steps += 1
                    inp = part.get("input") or {}
                    arg = inp.get("file_path") or inp.get("pattern") or inp.get("command") or ""
                    last = f"{part.get('name')} {Path(arg).name if inp.get('file_path') else arg}".strip()
                elif part.get("type") == "text":
                    last = "writing"
        elif e.get("type") == "result":
            last = "finishing"
        if e.get("type") == "tool_use" and e.get("tool_name"):             # gemini
            steps += 1
            params = e.get("parameters") or {}
            arg = params.get("file_path") or params.get("pattern") or params.get("command") or ""
            last = f"{e['tool_name']} {Path(arg).name if params.get('file_path') else arg}".strip()
        elif e.get("type") == "message" and e.get("role") == "assistant":
            last = "writing"
        item = e.get("item") or {}                                         # codex
        if e.get("type") == "item.started" and item.get("type") == "command_execution":
            steps += 1
            last = short_cmd(item.get("command") or "")
        elif e.get("type") == "item.completed" and item.get("type") == "agent_message":
            last = "thinking"
    return last, steps


def expected_reviewers(author: str, work: Path) -> list[str]:
    """Reviewers selected for this run, with the default as a pre-start fallback."""
    try:
        selected = [line.strip() for line in (work / "reviewers").read_text().splitlines() if line.strip()]
    except OSError:
        selected = []
    return selected or reviewers_for(author)


def review_progress(wt: str, author: str, completed: set[str] | None = None) -> str:
    """What a running review is doing, from <worktree>/.cross-review written by cross-review.sh."""
    work = Path(wt) / ".cross-review"
    try:
        phase, start = (work / "phase").read_text().split()[:2]
        start_ts = float(start)
    except (OSError, ValueError):
        return "starting"
    now = time.time()
    reviewers = expected_reviewers(author, work)
    events = {ev.name.split(".")[0]: ev for ev in work.glob("*.events.jsonl")}
    if phase == "tests":
        queued = ", ".join(who for who in reviewers if who not in (completed or set())) or "(none)"
        return f"tests running {mmss(now - start_ts)} · reviewers queued: {queued}"
    # finished reviewers: compact "who ✓", after the running ones so those are not cut off
    # the events file is cleared at run start, so it wins over an older report (--force re-review)
    ended = {who: run_ended(events[who]) if who in events else ("success" if who in (completed or set()) else "")
             for who in reviewers}
    done = [who for who in reviewers if ended[who]]
    parts = []
    done_parts = [f"{CYAN}{who}{RESET} {'✓' if ended[who] == 'success' else '✗'}" for who in done]
    active_names = []
    for who in (w for w in reviewers if w not in done):
        ev = events.get(who)
        if ev is None:
            parts.append(f"{CYAN}{who}{RESET} waiting")
            continue
        last, steps = last_action(ev)
        quiet = now - ev.stat().st_mtime
        alive = f"{GREEN}active{RESET}" if quiet < 45 else f"{YELLOW}quiet {mmss(quiet)}{RESET}"
        if quiet < 45:
            active_names.append(who)
        parts.append(f"{CYAN}{who}{RESET} {fit(last, 34).rstrip()} · {steps} steps · {alive}")
    elapsed = f"{mmss(now - start_ts)}"
    active = ",".join(active_names) or "none"
    if not parts:
        return f"review finalizing · {elapsed}"
    return f"active reviewers: {active} · remaining: " + " | ".join(parts + done_parts) + f" · {elapsed}"


def run_ended(ev: Path) -> str:
    """"success" / "failed" once the reviewer CLI wrote its final event, else "".
    claude/deepseek: result+subtype, gemini: result+status, codex: turn.completed."""
    try:
        lines = [line for line in ev.read_text(errors="replace").splitlines() if line.strip()]
        e = json.loads(lines[-1]) if lines else {}
        if e.get("type") == "turn.completed":
            return "success"
        if e.get("type") == "result":
            return "success" if (e.get("subtype") or e.get("status")) == "success" else "failed"
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def inbox_for(inbox: Path, repo: str, num: int) -> list[tuple[str, bool]]:
    """(author agent, notified) for review pointers still waiting in an author's inbox."""
    out = []
    for f in sorted(inbox.glob(f"*/{repo}-pr{num}-*.txt")):
        out.append((f.parent.name, Path(str(f) + ".notified").exists()))
    return out


# ── one line per PR ──────────────────────────────────────────
def reviewer_cells(reviews: dict[str, dict]) -> str:
    cells = []
    for r, s in reviews.items():
        v = s["verdict"]
        mark, col = {"APPROVE": ("✓", GREEN), "CHANGES_REQUESTED": ("✗", RED)}.get(v, ("~", MAGENTA))
        verdict_note = " コメント" if v == "COMMENT" else " 判定不明" if v not in {"APPROVE", "CHANGES_REQUESTED"} else ""
        sev = " ".join(f"{k}{n}" for k, n in s["sev"].items() if n)
        # Keep the result beside each reviewer; render_line also shows an early summary in narrow panes.
        test = (f" {RED}tests✗{RESET}" if s["tests_failed"]
                else f" {GREEN}tests✓{RESET}" if s.get("tests_ran") else "")
        test += f" {RED}{BOLD}secrets✗{RESET}" if s.get("secrets") else ""
        provider = PROVIDER_COLORS.get(r, DIM)
        cells.append(f"{provider}{r}{RESET} {col}{mark}{RESET}{MAGENTA + verdict_note + RESET}{(' ' + DIM + sev + RESET) if sev else ''}{test}")
    return "  ".join(cells)


def tests_badge(reviews: dict[str, dict]) -> str:
    """Test status for the current PR head, placed before the title to survive truncation."""
    if not reviews:
        return f"{DIM}test ~{RESET}"
    states = {s.get("tests_status", "unknown") for s in reviews.values()}
    if "failed" in states or any(s.get("tests_failed") for s in reviews.values()):
        return f"{RED}test ✖{RESET}"
    author_statuses = {s.get("author_tests_status", "unknown") for s in reviews.values()}
    if author_statuses & {"unknown", "not-reported"}:
        return f"{YELLOW}test ~{RESET}"
    elif states == {"passed"}:
        return f"{GREEN}test ✓{RESET}"
    return f"{YELLOW}test ~{RESET}"


def review_rounds(cfg: dict, repo: str, num: int) -> list[tuple[str, float, dict[str, dict]]]:
    """Every reviewed head of a PR, oldest first: (sha8, when, {reviewer: report summary})."""
    rounds: dict[str, tuple[float, dict[str, dict]]] = {}
    for done in Path(cfg["state_dir"]).glob(f"{repo}-{num}-*.done"):
        m = re.fullmatch(rf"{re.escape(repo)}-{num}-([0-9a-f]{{8}})-([a-z]+)\.done", done.name)
        if not m:
            continue
        sha, r = m.groups()
        report = Path(cfg["report_dir"]) / f"{repo}-pr{num}-{sha}-{r}.md"
        summary = summarize_report(report) if report.is_file() else {
            "verdict": "?", "sev": {}, "tests_failed": False, "author": ""}
        when, revs = rounds.get(sha, (0.0, {}))
        revs[r] = summary
        rounds[sha] = (max(when, done.stat().st_mtime), revs)
    return sorted(((sha, w, revs) for sha, (w, revs) in rounds.items()), key=lambda x: x[1])


def all_approved(revs: dict[str, dict]) -> bool:
    return bool(revs) and all(s["verdict"] == "APPROVE" and not s["tests_failed"] and not s.get("secrets")
                              for s in revs.values())


def report_has_blocking_findings(review: dict) -> bool:
    severity = review.get("sev") or {}
    # An APPROVE report can mention resolved medium findings from an earlier head.
    return bool(
        review.get("verdict") == "CHANGES_REQUESTED"
        or review.get("tests_failed")
        or review.get("secrets")
        or severity.get("高", 0)
        or (review.get("verdict") != "APPROVE" and severity.get("中", 0))
    )


def flag_names(revs: dict[str, dict]) -> list[str]:
    """Which checks failed in these reports: tests✗ / secrets✗."""
    return [f for f, hit in (("tests✗", any(s["tests_failed"] for s in revs.values())),
                             ("secrets✗", any(s.get("secrets") for s in revs.values()))) if hit]


def verdicts_approved(revs: dict[str, dict]) -> bool:
    """Every reviewer said APPROVE (tests / secrets aside) — the reviewers' final word on that head."""
    return bool(revs) and all(s["verdict"] == "APPROVE" for s in revs.values())


def classify(pr: dict, cfg: dict, running: set[tuple[str, str]]) -> dict:
    repo, num = cfg["name"], pr["number"]
    sha = (pr.get("headRefOid") or "")[:8]
    labels = [l["name"] for l in pr.get("labels") or []]
    machine = next((l.split(":", 1)[1] for l in labels if l.startswith("machine:")), "")
    author_login = (pr.get("author") or {}).get("login", "")
    agent = next((l.split(":", 1)[1] for l in labels if l.startswith("author:")), "")
    rounds = review_rounds(cfg, repo, num)
    reviews: dict[str, dict] = next((revs for s, _, revs in rounds if s == sha), {})
    # when the current head has no review (stopped, skipped, waiting), the last result is the newest earlier round
    earlier = [r for r in rounds if r[0] != sha]
    last = earlier[-1] if earlier else None
    approved = next((r[0] for r in reversed(rounds) if all_approved(r[2])), "")
    inbox = inbox_for(Path(cfg["inbox_dir"]), repo, num)
    # the agent that wrote the PR: author:X label > the reviews' author line > whose inbox got the review
    agent = agent or next((s["author"] for _, _, revs in rounds for s in revs.values()
                           if s["author"] not in ("", "unknown")), "") \
        or (inbox[0][0] if inbox else "")
    note = ""
    if pr["state"] == "MERGED":
        key, when = "merged", parse_time(pr.get("mergedAt"))
    elif pr["state"] == "CLOSED":
        key, when = "closed", parse_time(pr.get("closedAt"))
    else:
        when = parse_time(pr.get("updatedAt"))
        trusted = f" {cfg['trusted']} "
        if pr.get("isDraft"):
            key, note = "skipped", "draft"
        elif "no-cross-review" in labels:
            key, note = "skipped", "no-cross-review"
        elif pr.get("isCrossRepository"):
            key, note = "skipped", "from a fork"
        elif f" {author_login} " not in trusted:
            key, note = "skipped", f"author {author_login} not trusted"
        elif (repo, str(num)) in running:
            key, note = "running", review_progress(f"{cfg.get('wt', '')}-pr{num}", agent, set(reviews) | {
                r for r in NAMES if (Path(cfg["report_dir"]) / f"{repo}-pr{num}-{sha}-{r}.md").is_file()})
        elif not reviews and (Path(cfg["state_dir"]) / f"{repo}-{num}.limit").exists():
            key, note = "needs_you", f"review stopped — merge on GitHub, or cross-review.sh {repo} {num} --force"
        elif not reviews:
            key, note = "waiting", "next cron pass"
        else:
            verdicts = {s["verdict"] for s in reviews.values()}
            if "CHANGES_REQUESTED" in verdicts or any(s["tests_failed"] or s.get("secrets") for s in reviews.values()):
                key = "changes"
                who = agent or (inbox[0][0] if inbox else "author")
                told = all(n for _, n in inbox) if inbox else True
                note = f"→ {who} fixing" if told else f"→ {who} (not told yet: busy)"
            elif verdicts == {"APPROVE"}:
                key, note = "approved", "→ merge on GitHub"
            else:
                key = "reviewed"
    # every reviewer said APPROVE but the line is not APPROVED: show the reviewers' final word after the state.
    # CHANGES REQUESTED (tests✗ / secrets✗ on the current head): "→ APPROVED". NEEDS YOU: the current head was
    # never reviewed, so name the head they approved: "→ APPROVED @<sha> (head not reviewed)".
    final = ""
    if key == "changes" and verdicts_approved(reviews):
        final = "APPROVED"
        note = f"{note} · {' '.join(flag_names(reviews))}: see the reports"
    elif key == "needs_you" and last and verdicts_approved(last[2]):
        final = f"APPROVED @{last[0]} (head {sha} not reviewed)"
    if key in ("merged", "closed") and inbox:
        note = f"inbox: {inbox[0][0]} {len(inbox)} left"
    if key in ("needs_you", "skipped") and rounds:
        extra = f"{len(rounds)} rounds" + (f", all approved at {approved}" if approved else ", never all approved")
        note = f"{note} · {extra}" if note else extra
    return {"key": key, "when": when, "repo": repo, "num": num, "title": pr.get("title", ""),
            "base": pr.get("baseRefName") or "main", "agent": agent, "machine": machine,
            "reviews": reviews, "note": note, "final": final,
            "last": last if not reviews and key not in ("running",) else None}


def render_line(it: dict, repo_w: int, max_width: int = 0) -> str:
    label, color, icon = STATES[it["key"]]
    head = f"  {color}{icon} {label:<17}{RESET} {DIM}{fit(it['repo'], repo_w)}{RESET} {('#' + str(it['num'])):<5} "
    machine_name = fit(it["machine"], 8) if it.get("machine") else ""
    machine = f"{DIM}@{machine_name}{RESET} " if machine_name else ""
    final = f"  {GREEN}{BOLD}→ {it['final']}{RESET}" if it.get("final") else ""
    title = fit(it["title"], 44)
    # who wrote it → who reviewed it, e.g. "codex → claude ✓ 低2"
    pending = it["key"] in ("waiting", "running")
    if it["reviews"]:
        cells = reviewer_cells(it["reviews"])
    elif it.get("last"):
        cells = f"{DIM}last {it['last'][0]}:{RESET} " + reviewer_cells(it["last"][2])
    else:
        cells = f"{DIM}{'…' if pending else '—'}{RESET}"
    author = it["agent"] or "?"
    author_color = PROVIDER_COLORS.get(author, DIM)
    who = f"{author_color}{author}{RESET} → " + cells
    base_branch = it.get("base", "main")
    base = f"  {base_color(base_branch)}[base:{base_branch}]{RESET}"
    note = (f"  {it['note']}" if it["key"] == "running" else f"  {DIM}{it['note']}{RESET}") if it["note"] else ""
    when = f"{DIM}{ago(it['when']):>7}{RESET}" if it["when"] else " " * 7
    # Keep the human-facing running marker early; monitor reads active reviewers
    # from this note, not from the rendered reviewer cells.
    early_note = f"  {it['note']}  " if it.get("note") and it["key"] == "running" else ""
    trailing_note = "" if early_note else note
    test = tests_badge(it["reviews"])
    # The reviewer names in early_note drive monitor state, so keep that marker
    # ahead of the optional machine hint when the row is truncated.
    line = f"{head}{early_note}{machine}{test}  {title}  {when}  {who}{base}{final}{trailing_note}"
    return truncate_ansi(line, max_width) if max_width and width(line) > max_width else line


def history(repo: str, num: int, gh_repo: str, cfg: dict) -> int:
    """Every review round of one PR, oldest first — what to look at before deciding."""
    try:
        pr = pull_request_metadata(gh_repo, num)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        pr = {}
    head = (pr.get("headRefOid") or "")[:8]
    print(f"{BOLD}{repo} #{num}{RESET} {pr.get('title', '')}  {DIM}{pr.get('state', '?')} · head {head or '?'}"
          f" · {pr.get('commitCount', 0)} commits{RESET}")
    rounds, report_dir = review_rounds(cfg, repo, num), cfg["report_dir"]
    if not rounds:
        print(f"  {DIM}まだレビューされていません{RESET}")
        return 0
    for i, (sha, when, revs) in enumerate(rounds, 1):
        mark = f"{GREEN}all approved{RESET}" if all_approved(revs) else \
            (f"{GREEN}APPROVED{RESET} {DIM}({' '.join(flag_names(revs))} — see the reports){RESET}" if verdicts_approved(revs) else "")
        cur = f" {BOLD}← head{RESET}" if sha == head else ""
        print(f"  {i:>2}. {datetime.fromtimestamp(when):%m/%d %H:%M}  {sha}  {reviewer_cells(revs)}  {mark}{cur}")
    if head and head not in {r[0] for r in rounds}:
        print(f"  {YELLOW}head {head} はまだレビューされていません（止めた・スキップ・待ち）{RESET}")
    last_sha = rounds[-1][0]
    reports = sorted(Path(report_dir).glob(f"{repo}-pr{num}-{last_sha}-*.md"))
    print(f" 最後のレビュー（{last_sha}）:")
    for r in reports:
        print(f"  {r}")
    approved = next((r[0] for r in reversed(rounds) if all_approved(r[2])), "")
    print(f" 全員 APPROVE だった最後: {approved or 'なし'}")
    return 0


def workflow_review_json(repo: str, num: int, gh_repo: str, cfg: dict) -> int:
    """Return only completed reviews for the pull request's current head."""
    try:
        pr = pull_request_metadata(gh_repo, num)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": f"GitHub PR lookup failed: {type(exc).__name__}"}))
        return 2
    except (RuntimeError, ValueError) as exc:
        print(json.dumps({"error": f"GitHub PR lookup failed: {str(exc).splitlines()[0]}"}))
        return 2
    head = str(pr.get("headRefOid") or "")
    rounds, report_dir = review_rounds(cfg, repo, num), cfg["report_dir"]
    reviews = next((items for sha, _when, items in reversed(rounds) if sha == head[:8]), {})
    for provider, summary in reviews.items():
        summary["report"] = str(Path(report_dir) / f"{repo}-pr{num}-{head[:8]}-{provider}.md")
    labels = [item.get("name") for item in pr.get("labels", []) if isinstance(item, dict)]
    providers = set(NAMES)
    author = next((label.split(":", 1)[1] for label in labels
                   if isinstance(label, str) and label.startswith("author:")), "")
    if not author:
        author = next((str(item.get("author")) for item in reviews.values()
                       if isinstance(item, dict) and item.get("author") in providers), "")
    # everyone but the author (gemini only where installed: reviewers_for)
    expected = sorted(reviewers_for(author if author in providers else ""))
    missing = sorted(set(expected) - set(reviews))
    limit = Path(cfg["state_dir"]) / f"{repo}-{num}.limit"
    pr_state = pr.get("state")
    unsupported_verdict = any(review.get("verdict") not in {"APPROVE", "COMMENT", "CHANGES_REQUESTED"}
                              for review in reviews.values())
    if pr_state not in {"OPEN", "MERGED"}:
        review_status = "needs_human"
    elif limit.is_file() and missing:
        review_status = "needs_human"
    elif pr_state == "MERGED" and missing:
        review_status = "needs_human"
    elif missing:
        review_status = "pending"
    elif unsupported_verdict:
        review_status = "needs_human"
    elif any(report_has_blocking_findings(review) for review in reviews.values()):
        review_status = "needs_human" if pr_state == "MERGED" else "changes_requested"
    elif all_approved({name: reviews[name] for name in expected}):
        review_status = "approved"
    elif pr_state == "MERGED":
        review_status = "needs_human"
    else:
        # A complete set of COMMENT/APPROVE reports without blocking findings
        # is terminal review feedback, but not a unanimous approval.
        review_status = "reviewed"
    payload = {
        "repo": repo, "github_repo": gh_repo, "number": num,
        "url": pr.get("url"), "pr_state": pr.get("state"),
        "head_sha": head, "status": review_status, "expected_reviewers": expected,
        "missing_reviewers": missing,
        "reviews": {name: reviews[name] for name in expected if name in reviews},
    }
    if review_status == "needs_human":
        if pr_state == "MERGED":
            payload["reason"] = "docs PR merged before cross-review was fully approved"
        elif unsupported_verdict:
            payload["reason"] = "cross-review report contains an unsupported verdict"
        elif limit.is_file():
            payload["reason"] = "cross-review reached its round limit"
        else:
            payload["reason"] = "docs PR is closed without merge"
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def main() -> int:
    # name|gh repo|review worktree|report dir
    repos = [(line.split("|") + ["", ""])[:4] for line in os.environ.get("CR_REPOS", "").splitlines() if "|" in line]
    base = {k: os.environ.get(f"CR_{k.upper()}", "") for k in ("state_dir", "inbox_dir", "trusted")}
    if os.environ.get("CR_HISTORY"):                       # status.sh <repo> <PR>
        want_repo, want_num = os.environ["CR_HISTORY"].split("|")
        for name, gh_repo, wt, report_dir in repos:
            if name == want_repo or gh_repo == want_repo:
                cfg = dict(base, report_dir=report_dir)
                if os.environ.get("CR_WORKFLOW_JSON") == "1":
                    return workflow_review_json(name, int(want_num), gh_repo, cfg)
                return history(name, int(want_num), gh_repo, cfg)
        print(f"unknown repo: {want_repo}", file=sys.stderr)
        return 1
    done_days = float(os.environ.get("CROSS_REVIEW_DONE_DAYS", "3"))
    running = running_reviews()
    items, errors = [], []
    stale_repos: list[tuple[str, float]] = []
    failed_repos: list[tuple[str, str]] = []
    uncached_repos: list[str] = []
    cooldown = cooldown_remaining()
    cooldown_kind = cooldown_reason() if cooldown else ""
    for name, gh_repo, wt, report_dir in repos:
        cfg = dict(base, name=name, wt=wt, report_dir=report_dir,
                   trusted=base["trusted"] or gh_repo.split("/")[0])
        try:
            gh_timeout = float(os.environ.get("CR_GH_TIMEOUT", "12"))
        except ValueError:
            gh_timeout = 12
        if cooldown:
            prs = None
            reason = f"cooldown {cooldown}s"
        else:
            try:
                os.environ["CR_GH_TIMEOUT"] = str(gh_timeout)
                prs = list_pull_requests(gh_repo, "all", limit=40)
            except subprocess.TimeoutExpired:
                prs = None
                reason = f"timeout {gh_timeout:g}s"
            except OSError as exc:
                prs = None
                reason = str(exc).splitlines()[0]
            except (RuntimeError, ValueError) as exc:
                prs = None
                reason = str(exc).splitlines()[0]
        if prs is not None:
            try:
                save_pr_cache(base["state_dir"], name, gh_repo, prs)
            except OSError:
                pass
        if prs is None:
            try:
                cache_max_age = float(os.environ.get("CROSS_REVIEW_CACHE_MAX_AGE_SECONDS", "86400"))
            except ValueError:
                cache_max_age = 86400
            cached = load_pr_cache(base["state_dir"], name, gh_repo, cache_max_age)
            if cached is None:
                if cooldown:
                    uncached_repos.append(name)
                    continue
                failed_repos.append((name, reason))
                continue
            prs, cached_at = cached
            stale_repos.append((name, max(0.0, time.time() - cached_at)))
        for pr in prs:
            if not isinstance(pr, dict):
                continue
            items.append(classify(pr, cfg, running))

    if not cooldown:
        cooldown = cooldown_remaining()
        if cooldown:
            cooldown_kind = cooldown_reason()
            deferred = [(name, reason) for name, reason in failed_repos if "cooldown active" in reason]
            uncached_repos.extend(name for name, _reason in deferred)
            failed_repos = [(name, reason) for name, reason in failed_repos if "cooldown active" not in reason]

    if cooldown:
        minutes, seconds = divmod(cooldown, 60)
        reason = {"rate_limit": "rate limit", "request_timeout": "request timeout"}.get(
            cooldown_kind, "GitHub API")
        oldest = max((age for _name, age in stale_repos), default=None)
        cache_age = f" · cache oldest {age_text(oldest)}" if oldest is not None else ""
        errors.append(f"  {YELLOW}GitHub cooldown ({reason}): polling paused · auto retry in {minutes}:{seconds:02d}"
                      f"{cache_age}{RESET}")
        if uncached_repos:
            errors.append(f"  {YELLOW}No cached PR data: {', '.join(uncached_repos)}{RESET}")
    if stale_repos and not cooldown:
        names = ", ".join(name for name, _age in stale_repos)
        oldest = max(age for _name, age in stale_repos)
        errors.append(f"  {YELLOW}GitHub stale cache: {names}（最古 {age_text(oldest)}）{RESET}")
    if failed_repos:
        names = ", ".join(name for name, _reason in failed_repos)
        reason = failed_repos[0][1]
        errors.append(f"  {RED}GitHub PR取得失敗: {names}（{reason}）{RESET}")

    open_items = sorted((i for i in items if i["key"] in OPEN_ORDER), key=lambda i: -i["when"])
    cutoff = time.time() - done_days * 86400
    done_items = sorted((i for i in items if i["key"] in ("merged", "closed") and i["when"] >= cutoff),
                        key=lambda i: -i["when"])
    repo_w = max([width(r[0]) for r in repos] or [10])

    counts = {k: sum(1 for i in open_items if i["key"] == k) for k in OPEN_ORDER}
    summary = " · ".join(f"{STATES[k][1]}{counts[k]} {STATES[k][0].lower()}{RESET}"
                         for k in OPEN_ORDER if counts[k] and k != "skipped")
    max_width = int(os.environ.get("CR_MAX_WIDTH") or 0)
    summary_line = f"{BOLD}{CYAN}cross-review{RESET}  {summary or DIM + 'no open PRs' + RESET}"
    print(truncate_ansi(summary_line, max_width) if max_width and width(summary_line) > max_width else summary_line)
    if not repos:
        print(f"  {YELLOW}対象リポジトリがありません（config.local.sh の REPOS）{RESET}")
    display_errors = [truncate_ansi(line, max_width) if max_width and width(line) > max_width else line for line in errors]
    print(*display_errors, sep="\n") if display_errors else None
    print(f" {BOLD}Open{RESET}")
    print("\n".join(render_line(i, repo_w, max_width) for i in open_items) or f"  {DIM}none{RESET}")
    print(f" {BOLD}Done{RESET} {DIM}(last {done_days:g} days · {len(done_items)}){RESET}")
    # Done gets whatever height is left: the board passes its free lines in CR_MAX_LINES
    budget = int(os.environ.get("CR_MAX_LINES") or 0)
    if budget:
        used = 1 + len(errors) + 1 + max(1, len(open_items)) + 1 + 1   # header, errors, Open, its rows, Done, cron
        max_done = max(3, budget - used - (1 if len(done_items) > budget - used else 0))
    else:
        max_done = int(os.environ.get("CROSS_REVIEW_DONE_MAX") or 15)
    print("\n".join(render_line(i, repo_w, max_width) for i in done_items[:max_done]) or f"  {DIM}none{RESET}")
    if len(done_items) > max_done:
        print(f"  {DIM}… {len(done_items) - max_done} more{RESET}")
    print(os.environ.get("CR_CRON_LINE", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
