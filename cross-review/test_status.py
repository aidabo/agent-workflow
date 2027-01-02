#!/usr/bin/env python3
"""status.py classify() on fake state / report files.  python3 -m unittest cross-review/test_status.py"""
import os
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

os.environ["CR_NO_COLOR"] = "1"
# The default reviewers here are those of a machine without gemini (gemini joins only where installed and
# within AGENT_WORKFLOW_MAX_REVIEWERS, default 2).
os.environ["PATH"] = os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep)
                                     if not (Path(d) / "gemini").exists())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first
sys.path.insert(0, str(Path(__file__).resolve().parent))
import status as S  # noqa: E402

PLAIN = re.compile(r"\x1b\[[0-9;]*m")


class Classify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.state, self.reports, inbox = root / "s", root / "r", root / "i"
        for d in (self.state, self.reports, inbox):
            d.mkdir()
        self.cfg = {"name": "x", "state_dir": str(self.state), "report_dir": str(self.reports),
                    "inbox_dir": str(inbox), "trusted": "me", "wt": ""}
        self.age = 3600

    def tearDown(self):
        self.tmp.cleanup()

    def round(self, sha: str, verdict: str, tests_failed: bool = False):
        """One review round on head `sha` (8 hex) by codex and deepseek; later calls are newer."""
        self.age -= 60
        for r in ("codex", "deepseek"):
            done = self.state / f"x-9-{sha}-{r}.done"
            done.touch()
            os.utime(done, (time.time() - self.age,) * 2)
            tests = "- exit=1: yarn typecheck" if tests_failed else "- exit=0: yarn test"
            (self.reports / f"x-pr9-{sha}-{r}.md").write_text(
                f"- head: `{sha}` / author: claude / reviewed: x\n- tests: {tests}\n- secrets: none\n\n## 判定\n{verdict}\n",
                encoding="utf-8")

    def classify(self, head: str):
        pr = {"number": 9, "title": "t", "state": "OPEN", "headRefOid": head + "00", "updatedAt": "",
              "labels": [{"name": "author:claude"}], "author": {"login": "me"}}
        it = S.classify(pr, self.cfg, set())
        return it, PLAIN.sub("", S.render_line(it, 4))

    def test_approved(self):
        self.round("aaaaaaaa", "APPROVE")
        it, line = self.classify("aaaaaaaa")
        self.assertEqual((it["key"], it["final"]), ("approved", ""))
        self.assertNotIn("→ APPROVED", line)

    def test_machine_label_is_visible_in_status_row(self):
        pr = {"number": 9, "title": "t", "state": "OPEN", "headRefOid": "aaaaaaaa00", "updatedAt": "",
              "labels": [{"name": "author:claude"}, {"name": "machine:devbox"}],
              "author": {"login": "me"}}
        item = S.classify(pr, self.cfg, set())
        line = PLAIN.sub("", S.render_line(item, 4, max_width=70))
        self.assertEqual(item["machine"], "devbox")
        self.assertIn("@devbox", line)

    def test_running_reviewer_marker_survives_narrow_machine_rows(self):
        for max_width, active in ((70, "deepseek"), (63, "deepseek"), (63, "claude,codex")):
            with self.subTest(max_width=max_width, active=active):
                item = {
                    "key": "running", "repo": "repo", "num": 9, "title": "review running",
                    "when": 0, "agent": "claude", "reviews": {}, "base": "main", "final": "",
                    "machine": "devbox", "note": f"active reviewers: {active} · remaining: none",
                }
                line = PLAIN.sub("", S.render_line(item, 4, max_width=max_width))
                marker = line.split("active reviewers:", 1)[1].split("·", 1)[0].casefold()
                detected = re.findall(r"\b(?:claude|codex|deepseek)\b", marker)
                self.assertTrue(set(active.split(",")).intersection(detected), line)

    def test_machine_label_is_omitted_when_absent(self):
        item = {"key": "waiting", "repo": "repo", "num": 9, "title": "t", "when": 0,
                "agent": "claude", "reviews": {}, "base": "main", "final": "", "note": ""}
        line = PLAIN.sub("", S.render_line(item, 4, max_width=70))
        self.assertNotIn("@devbox", line)

    def test_changes_requested_by_a_reviewer_has_no_final(self):
        self.round("aaaaaaaa", "CHANGES_REQUESTED")
        it, line = self.classify("aaaaaaaa")
        self.assertEqual((it["key"], it["final"]), ("changes", ""))
        self.assertIn("claude fixing", line)

    def test_all_approve_with_tests_failed_shows_final(self):
        self.round("aaaaaaaa", "APPROVE", tests_failed=True)
        it, line = self.classify("aaaaaaaa")
        self.assertEqual((it["key"], it["final"]), ("changes", "APPROVED"))
        self.assertIn("→ APPROVED", line)
        self.assertIn("claude fixing · tests✗: see the reports", line)
        self.assertNotIn("secrets✗", line)

    def report(self, tests_line: str, body: str = "", author_tests: str = "not-reported") -> dict:
        path = self.reports / "one.md"
        path.write_text(f"- head: `aaaaaaaa` / author: claude / reviewed: x\n- tests: {tests_line}\n"
                        f"- author-tests: {author_tests}\n- secrets: none\n\n## 判定\nAPPROVE\n{body}",
                        encoding="utf-8")
        s = S.summarize_report(path)
        return s, PLAIN.sub("", S.reviewer_cells({"codex": s}))

    def test_tests_pass_mark(self):
        s, cell = self.report("- exit=0: yarn --cwd apps/host typecheck - exit=0: yarn --cwd apps/host vitest related --run")
        self.assertEqual((s["tests_ran"], s["tests_failed"]), (True, False))
        self.assertEqual(cell, "codex ✓ tests✓")

    def test_tests_fail_mark_when_any_command_fails(self):
        s, cell = self.report("- exit=0: yarn typecheck - exit=2: yarn vitest")
        self.assertEqual((s["tests_ran"], s["tests_failed"]), (True, True))
        self.assertEqual(cell, "codex ✓ tests✗")

    def test_no_mark_without_tests(self):
        for line, expected in (("(このリポジトリにテスト設定なし) ", "test ~"),
                               ("(テストは実行していない)", "test ~")):
            s, cell = self.report(line)
            self.assertEqual((s["tests_ran"], s["tests_failed"]), (False, False))
            self.assertEqual(cell, "codex ✓")
            self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": s})), expected)

    def test_missing_author_test_metadata_in_legacy_report_is_unknown(self):
        path = self.reports / "legacy.md"
        path.write_text(
            "- head: `aaaaaaaa` / author: claude / reviewed: x\n"
            "- tests: このリポジトリにテスト設定なし\n- secrets: none\n\n## 判定\nAPPROVE\n",
            encoding="utf-8",
        )
        summary = S.summarize_report(path)
        self.assertEqual(summary["author_tests_status"], "unknown")
        self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": summary})), "test ~")

    def test_monitor_test_symbol_reflects_review_test_result(self):
        current, _ = self.report("- exit=0: make test", author_tests="current")
        no_author_report, _ = self.report("- exit=0: make test", author_tests="not-reported")
        missing_sha_with_review_pass, _ = self.report("- exit=0: make test", author_tests="missing-head")
        stale_with_review_pass, _ = self.report("- exit=0: make test", author_tests="stale")
        no_current_with_review_pass, _ = self.report("- exit=0: make test", author_tests="missing-current-head")
        error_with_review_pass, _ = self.report("- exit=0: make test", author_tests="error")
        no_author_report_with_failure, _ = self.report("- exit=2: make test", author_tests="not-reported")
        stale, _ = self.report("- このリポジトリにテスト設定なし", author_tests="stale")
        missing, _ = self.report("- このリポジトリにテスト設定なし", author_tests="missing-head")
        no_current, _ = self.report("- このリポジトリにテスト設定なし", author_tests="missing-current-head")
        error, _ = self.report("- このリポジトリにテスト設定なし", author_tests="error")
        self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": current})), "test ✓")
        self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": no_author_report})), "test ~")
        self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": missing_sha_with_review_pass})), "test ✓")
        for summary in (stale_with_review_pass, no_current_with_review_pass, error_with_review_pass):
            self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": summary})), "test ✓")
        self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": no_author_report_with_failure})), "test ✖")
        for summary in (stale, missing, no_current, error):
            self.assertEqual(PLAIN.sub("", S.tests_badge({"codex": summary})), "test ~")

    def test_author_test_marker_is_read_only_from_report_header(self):
        path = self.reports / "one.md"
        path.write_text(
            "- head: `aaaaaaaa` / author: claude / reviewed: x\n"
            "- tests: - exit=0: make check\n- author-tests: current\n- secrets: none\n\n"
            "## 作者のテスト情報\n> Head: `aaaaaaaa`\n## 指摘\n- author-tests: stale\n",
            encoding="utf-8",
        )
        self.assertEqual(S.summarize_report(path)["author_tests_status"], "current")

    def test_tests_badge_stays_visible_with_medium_and_low_findings_in_narrow_monitor(self):
        self.round("aaaaaaaa", "APPROVE")
        report = self.reports / "x-pr9-aaaaaaaa-codex.md"
        report.write_text(report.read_text(encoding="utf-8") + "\n## 指摘\n- [中] note\n- [低] note\n", encoding="utf-8")
        it, _ = self.classify("aaaaaaaa")
        line = PLAIN.sub("", S.render_line(it, 4, max_width=70))
        self.assertRegex(line, r"#9\s+test ~\s+t")
        self.assertEqual(it["reviews"]["codex"]["sev"]["中"], 1)
        self.assertEqual(it["reviews"]["codex"]["sev"]["低"], 1)

    def test_mixed_pass_and_skip_does_not_claim_all_tests_passed(self):
        passed, _ = self.report("- exit=0: yarn test", author_tests="current")
        skipped, _ = self.report("- skip: host tests (no host files)", author_tests="current")
        self.assertEqual(
            PLAIN.sub("", S.tests_badge({"codex": passed, "deepseek": skipped})),
            "test ~",
        )

    def test_report_test_states_cover_failed_partial_and_skipped(self):
        for line, expected in (
            ("- exit=2: yarn test", "failed"),
            ("- exit=0: yarn test - skip: host tests (no host files)", "partial"),
            ("- skip: host tests (no host files)", "skipped"),
        ):
            with self.subTest(line=line):
                summary, _ = self.report(line)
                self.assertEqual(summary["tests_status"], expected)

    def test_running_row_keeps_active_reviewer_marker_in_narrow_monitor(self):
        item = {
            "key": "running", "repo": "repo", "num": 9, "title": "review running",
            "when": 0, "agent": "claude", "reviews": {}, "base": "main", "final": "",
            "note": "active reviewers: codex · remaining: deepseek waiting",
        }
        line = PLAIN.sub("", S.render_line(item, 4, max_width=63))
        self.assertIn("active reviewers: codex", line)

    def test_comment_mark_explains_that_review_is_not_an_approval(self):
        path = self.reports / "one.md"
        path.write_text(
            "- head: `aaaaaaaa` / author: claude / reviewed: x\n"
            "- tests: - exit=0: yarn test\n- secrets: none\n\n## 判定\nCOMMENT\n",
            encoding="utf-8",
        )
        summary = S.summarize_report(path)
        self.assertEqual(PLAIN.sub("", S.reviewer_cells({"codex": summary})), "codex ~ コメント tests✓")

    def test_unknown_review_mark_is_explicitly_unresolved(self):
        summary = {"verdict": "?", "sev": {}, "tests_failed": False, "tests_ran": False, "secrets": False}
        self.assertEqual(PLAIN.sub("", S.reviewer_cells({"codex": summary})), "codex ~ 判定不明")

    def test_exit_inside_a_command_and_quotes_in_the_body_do_not_count(self):
        s, cell = self.report("- exit=0: sh -c 'echo exit=1; true'",
                              body="\n## テスト\n- tests: - exit=1: yarn typecheck（前回の例）\n")
        self.assertEqual((s["tests_ran"], s["tests_failed"]), (True, False))
        self.assertEqual(cell, "codex ✓ tests✓")

    def test_needs_you_names_the_approved_head(self):
        self.round("bbbbbbbb", "CHANGES_REQUESTED")
        self.round("aaaaaaaa", "APPROVE", tests_failed=True)
        (self.state / "x-9.limit").touch()
        it, line = self.classify("cccccccc")
        self.assertEqual(it["key"], "needs_you")
        self.assertEqual(it["final"], "APPROVED @aaaaaaaa (head cccccccc not reviewed)")
        self.assertIn("never all approved", line)
        self.assertIn("test ~", line)

    def test_needs_you_after_changes_has_no_final(self):
        self.round("aaaaaaaa", "CHANGES_REQUESTED")
        (self.state / "x-9.limit").touch()
        it, _ = self.classify("cccccccc")
        self.assertEqual((it["key"], it["final"]), ("needs_you", ""))

    def test_running_tests_names_expected_reviewers(self):
        work = Path(self.tmp.name) / "work"
        work.mkdir()
        (work / ".cross-review").mkdir()
        (work / ".cross-review" / "phase").write_text(f"tests {time.time()}\n", encoding="utf-8")
        note = S.review_progress(str(work), "claude")
        self.assertIn("tests running", note)
        self.assertIn("reviewers queued: codex, deepseek", note)

    def test_running_review_reports_active_and_waiting_reviewers(self):
        work = Path(self.tmp.name) / "work"
        cross = work / ".cross-review"
        cross.mkdir(parents=True)
        (cross / "phase").write_text(f"review {time.time()}\n", encoding="utf-8")
        (cross / "reviewers").write_text("codex\ndeepseek\n", encoding="utf-8")
        (cross / "codex.events.jsonl").write_text(
            '{"type":"item.started","item":{"type":"command_execution","command":"sed index.ts"}}\n',
            encoding="utf-8",
        )
        note = S.review_progress(str(work), "claude")
        self.assertIn("codex", note)
        self.assertIn("active", note)
        self.assertIn("deepseek waiting", note)

    def test_running_review_progress_omits_completed_reviewer(self):
        work = Path(self.tmp.name) / "work"
        cross = work / ".cross-review"
        cross.mkdir(parents=True)
        (cross / "phase").write_text(f"review {time.time()}\n", encoding="utf-8")
        (cross / "reviewers").write_text("claude\ndeepseek\n", encoding="utf-8")
        note = S.review_progress(str(work), "codex", {"claude"})
        self.assertIn("remaining: deepseek waiting", note)
        self.assertIn("claude ✓", note)
        self.assertNotIn("claude writing", note)

    def test_running_review_lists_running_first_and_ended_runs_as_done(self):
        work = Path(self.tmp.name) / "work"
        cross = work / ".cross-review"
        cross.mkdir(parents=True)
        (cross / "phase").write_text(f"review {time.time()}\n", encoding="utf-8")
        (cross / "reviewers").write_text("codex\ndeepseek\ngemini\n", encoding="utf-8")
        (cross / "codex.events.jsonl").write_text(
            '{"type":"item.completed","item":{"type":"agent_message"}}\n{"type":"turn.completed"}\n', encoding="utf-8")
        (cross / "gemini.events.jsonl").write_text(
            '{"type":"tool_use","tool_name":"read_file","parameters":{"file_path":"a.py"}}\n', encoding="utf-8")
        note = S.review_progress(str(work), "claude", {"deepseek"})
        self.assertIn("active reviewers: gemini · remaining: gemini read_file a.py", note)
        self.assertIn("codex ✓", note)
        self.assertIn("deepseek ✓", note)
        self.assertNotIn("thinking", note)
        self.assertLess(note.index("gemini"), note.index("codex"))

    def _running(self, reviewers, events, completed=None):
        work = Path(self.tmp.name) / "work"
        cross = work / ".cross-review"
        cross.mkdir(parents=True, exist_ok=True)
        (cross / "phase").write_text(f"review {time.time()}\n", encoding="utf-8")
        (cross / "reviewers").write_text("\n".join(reviewers) + "\n", encoding="utf-8")
        for old in cross.glob("*.events.jsonl"):
            old.unlink()
        for who, text in events.items():
            (cross / f"{who}.events.jsonl").write_text(text + "\n", encoding="utf-8")
        return S.review_progress(str(work), "codex", completed or set())

    def test_result_success_events_show_done(self):
        note = self._running(["claude", "deepseek", "gemini"], {
            "claude": '{"type":"result","subtype":"success"}',
            "deepseek": '{"type":"result","subtype":"success"}',
            "gemini": '{"type":"result","status":"success"}',
        })
        self.assertIn("review finalizing", note)
        note = self._running(["claude", "deepseek", "gemini"], {
            "claude": '{"type":"result","subtype":"success"}',
            "deepseek": '{"type":"assistant"}',
            "gemini": '{"type":"result","status":"success"}',
        })
        self.assertIn("claude ✓", note)
        self.assertIn("gemini ✓", note)
        self.assertIn("remaining: deepseek", note)

    def test_failed_result_shows_failed_not_done(self):
        note = self._running(["claude", "gemini"], {
            "claude": '{"type":"result","subtype":"error_max_turns"}',
            "gemini": '{"type":"assistant"}',
        })
        self.assertIn("claude ✗", note)
        self.assertNotIn("claude ✓", note)

    def test_rerun_with_old_report_but_fresh_events_is_running(self):
        note = self._running(["claude", "deepseek"], {
            "claude": '{"type":"assistant"}',
        }, completed={"claude"})
        self.assertNotIn("claude ✓", note)
        self.assertIn("active reviewers: claude", note)
        note = self._running(["claude", "deepseek"], {}, completed={"claude"})
        self.assertIn("claude ✓", note)


class StatusCacheTests(unittest.TestCase):
    def test_workflow_review_json_stops_for_merged_unreviewed_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, reports = root / "state", root / "reports"
            state.mkdir()
            reports.mkdir()
            cfg = {"state_dir": str(state), "report_dir": str(reports)}
            pr = {
                "title": "Workflow docs", "state": "MERGED", "headRefOid": "a" * 40,
                "labels": [{"name": "author:codex"}], "url": "https://github.com/owner/repo/pull/17",
            }
            output = io.StringIO()
            with patch.object(S, "pull_request_metadata", return_value=pr), contextlib.redirect_stdout(output):
                self.assertEqual(S.workflow_review_json("repo", 17, "owner/repo", cfg), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "needs_human")
            self.assertEqual(result["missing_reviewers"], ["claude", "deepseek"])
            self.assertEqual(result["reason"], "docs PR merged before cross-review was fully approved")

    def test_workflow_review_json_marks_merged_changes_requested_as_needs_human(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, reports = root / "state", root / "reports"
            state.mkdir()
            reports.mkdir()
            cfg = {"state_dir": str(state), "report_dir": str(reports)}
            head = "c" * 40
            pr = {
                "title": "Workflow docs", "state": "MERGED", "headRefOid": head,
                "labels": [{"name": "author:codex"}], "url": "https://github.com/owner/repo/pull/17",
            }
            for reviewer, verdict in (("claude", "CHANGES_REQUESTED"), ("deepseek", "APPROVE")):
                (state / f"repo-17-{head[:8]}-{reviewer}.done").touch()
                (reports / f"repo-pr17-{head[:8]}-{reviewer}.md").write_text(
                    f"- head: {head[:8]} / author: codex / reviewed: now\n"
                    "- tests: (not configured)\n- secrets: none\n\n## 判定\n"
                    f"{verdict}\n",
                    encoding="utf-8",
                )
            (state / "repo-17.limit").touch()
            output = io.StringIO()
            with patch.object(S, "pull_request_metadata", return_value=pr), contextlib.redirect_stdout(output):
                self.assertEqual(S.workflow_review_json("repo", 17, "owner/repo", cfg), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "needs_human")
            self.assertEqual(result["reason"], "docs PR merged before cross-review was fully approved")

    def test_workflow_review_json_accepts_approved_merged_head_despite_resolved_medium_mention(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, reports = root / "state", root / "reports"
            state.mkdir()
            reports.mkdir()
            cfg = {"state_dir": str(state), "report_dir": str(reports)}
            head = "f" * 40
            pr = {"title": "Workflow docs", "state": "MERGED", "headRefOid": head,
                  "labels": [{"name": "author:codex"}], "url": "https://github.com/owner/repo/pull/17"}
            for reviewer in ("claude", "deepseek"):
                (state / f"repo-17-{head[:8]}-{reviewer}.done").touch()
                (reports / f"repo-pr17-{head[:8]}-{reviewer}.md").write_text(
                    f"- head: {head} / author: codex / reviewed: now\n"
                    "- tests: passed\n- secrets: none\n\n## 判定\nAPPROVE\n\n"
                    "## 指摘\n- [中] 前回の指摘は解消\n", encoding="utf-8")
            (state / "repo-17.limit").touch()
            output = io.StringIO()
            with patch.object(S, "pull_request_metadata", return_value=pr), contextlib.redirect_stdout(output):
                self.assertEqual(S.workflow_review_json("repo", 17, "owner/repo", cfg), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "approved")
            self.assertEqual(result["missing_reviewers"], [])

    def test_workflow_review_json_allows_approval_only_after_full_current_head_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, reports = root / "state", root / "reports"
            state.mkdir()
            reports.mkdir()
            cfg = {"state_dir": str(state), "report_dir": str(reports)}
            head = "b" * 40
            pr = {
                "title": "Workflow docs", "state": "OPEN", "headRefOid": head,
                "labels": [{"name": "author:codex"}], "url": "https://github.com/owner/repo/pull/17",
            }
            for reviewer in ("claude", "deepseek"):
                (state / f"repo-17-{head[:8]}-{reviewer}.done").touch()
                (reports / f"repo-pr17-{head[:8]}-{reviewer}.md").write_text(
                    f"- head: {head[:8]} / author: codex / reviewed: now\n"
                    "- tests: (not configured)\n- secrets: none\n\n## 判定\nAPPROVE\n",
                    encoding="utf-8",
                )
            output = io.StringIO()
            with patch.object(S, "pull_request_metadata", return_value=pr), contextlib.redirect_stdout(output):
                self.assertEqual(S.workflow_review_json("repo", 17, "owner/repo", cfg), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "approved")
            self.assertEqual(result["missing_reviewers"], [])
            self.assertEqual(result["head_sha"], head)

    def test_workflow_review_json_marks_clean_comment_reports_as_reviewed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, reports = root / "state", root / "reports"
            state.mkdir()
            reports.mkdir()
            cfg = {"state_dir": str(state), "report_dir": str(reports)}
            head = "d" * 40
            pr = {
                "title": "Implementation", "state": "OPEN", "headRefOid": head,
                "labels": [{"name": "author:codex"}], "url": "https://github.com/owner/repo/pull/18",
            }
            for reviewer in ("claude", "deepseek"):
                (state / f"repo-18-{head[:8]}-{reviewer}.done").touch()
                (reports / f"repo-pr18-{head[:8]}-{reviewer}.md").write_text(
                    f"- head: {head[:8]} / author: codex / reviewed: now\n"
                    "- tests: (not configured)\n- secrets: none\n\n## 判定\nCOMMENT\n",
                    encoding="utf-8",
                )
            output = io.StringIO()
            with patch.object(S, "pull_request_metadata", return_value=pr), contextlib.redirect_stdout(output):
                self.assertEqual(S.workflow_review_json("repo", 18, "owner/repo", cfg), 0)
            self.assertEqual(json.loads(output.getvalue())["status"], "reviewed")

    def test_workflow_review_json_never_treats_blocking_or_unknown_comment_as_clean(self):
        for verdict, finding, expected in (
            ("CHANGES_REQUESTED", "- [低] `src/file.py:1` — requested change", "changes_requested"),
            ("COMMENT", "- [高] `src/file.py:1` — blocking issue", "changes_requested"),
            ("APPROVE", "- [高] `src/file.py:1` — blocking issue", "changes_requested"),
            ("UNKNOWN", "- [低] `src/file.py:1` — unclear verdict", "needs_human"),
        ):
            with self.subTest(verdict=verdict), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state, reports = root / "state", root / "reports"
                state.mkdir()
                reports.mkdir()
                cfg = {"state_dir": str(state), "report_dir": str(reports)}
                head = "e" * 40
                pr = {
                    "title": "Implementation", "state": "OPEN", "headRefOid": head,
                    "labels": [{"name": "author:codex"}], "url": "https://github.com/owner/repo/pull/19",
                }
                for reviewer in ("claude", "deepseek"):
                    (state / f"repo-19-{head[:8]}-{reviewer}.done").touch()
                    (reports / f"repo-pr19-{head[:8]}-{reviewer}.md").write_text(
                        f"- head: {head[:8]} / author: codex / reviewed: now\n"
                        "- tests: (not configured)\n- secrets: none\n\n## 判定\n"
                        f"{verdict}\n\n## 指摘\n{finding}\n",
                        encoding="utf-8",
                    )
                output = io.StringIO()
                with patch.object(S, "pull_request_metadata", return_value=pr), contextlib.redirect_stdout(output):
                    self.assertEqual(S.workflow_review_json("repo", 19, "owner/repo", cfg), 0)
                self.assertEqual(json.loads(output.getvalue())["status"], expected)

    def test_round_trip_repository_pr_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            prs = [{"number": 1, "state": "OPEN"}]
            S.save_pr_cache(tmp, "display", "owner/repo", prs)
            loaded = S.load_pr_cache(tmp, "display", "owner/repo")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded[0], prs)
            path = S.pr_cache_path(tmp, "display", "owner/repo")
            self.assertEqual(path.name, "display--owner_repo.json")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_invalid_cache_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = S.pr_cache_path(tmp, "repo", "owner/repo")
            path.parent.mkdir(parents=True)
            path.write_text("not json")
            self.assertIsNone(S.load_pr_cache(tmp, "repo", "owner/repo"))

    def test_cache_rejects_other_repository_and_expired_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            S.save_pr_cache(tmp, "repo", "owner/one", [{"number": 1}])
            self.assertIsNone(S.load_pr_cache(tmp, "repo", "owner/two"))
            self.assertIsNone(S.load_pr_cache(tmp, "repo", "owner/one", max_age=0))
            self.assertEqual(S.age_text(7200), "2時間前")
            self.assertEqual(S.age_text(172800), "2日前")

    def test_main_uses_stale_cache_and_compacts_gateway_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            inbox = root / "inbox"
            reports = root / "reports"
            for path in (state, inbox, reports):
                path.mkdir()
            S.save_pr_cache(str(state), "repo", "owner/repo", [{
                "number": 1, "title": "Cached PR", "state": "OPEN", "headRefOid": "a" * 40,
                "isDraft": False, "labels": [{"name": "author:codex"}], "isCrossRepository": False,
                "author": {"login": "owner"}, "updatedAt": "2026-01-01T00:00:00Z",
                "mergedAt": None, "closedAt": None,
            }])
            env = {
                "CR_REPOS": f"repo|owner/repo|/tmp/wt|{reports}|",
                "CR_STATE_DIR": str(state), "CR_INBOX_DIR": str(inbox), "CR_TRUSTED": "owner",
                "CR_MAX_LINES": "20", "CR_CRON_LINE": "cron",
            }
            failure = SimpleNamespace(returncode=1, stdout="", stderr="HTTP 504: Gateway Timeout")
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=True), \
                 patch.object(S, "running_reviews", return_value=set()), \
                 patch.object(S.subprocess, "run", return_value=failure), \
                 contextlib.redirect_stdout(output):
                self.assertEqual(S.main(), 0)
            rendered = PLAIN.sub("", output.getvalue())
            self.assertIn("GitHub stale cache: repo", rendered)
            self.assertIn("Cached PR", rendered)
            self.assertNotIn("PR を取得できません", rendered)

    def test_main_handles_timeout_without_cache_as_compact_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            inbox = root / "inbox"
            reports = root / "reports"
            for path in (state, inbox, reports):
                path.mkdir()
            env = {
                "CR_NO_COLOR": "1", "CR_REPOS": f"repo|owner/repo|/tmp/wt|{reports}|",
                "CR_STATE_DIR": str(state), "CR_INBOX_DIR": str(inbox), "CR_TRUSTED": "owner",
                "CR_MAX_LINES": "20", "CR_MAX_WIDTH": "80", "CR_CRON_LINE": "cron", "CR_GH_TIMEOUT": "3",
            }
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=True), \
                 patch.object(S, "running_reviews", return_value=set()), \
                 patch.object(S.subprocess, "run", side_effect=subprocess.TimeoutExpired(["gh"], 3)), \
                 contextlib.redirect_stdout(output):
                self.assertEqual(S.main(), 0)
            rendered = PLAIN.sub("", output.getvalue())
            self.assertIn("GitHub PR取得失敗: repo（timeout 3s）", rendered)
            self.assertLessEqual(max(map(len, rendered.splitlines())), 80)


if __name__ == "__main__":
    unittest.main()
