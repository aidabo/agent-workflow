#!/usr/bin/env python3
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first

ROOT = Path(__file__).resolve().parents[1]
OBSERVER = ROOT / "bin" / "agent-merge-observe"


class MergeObserverTests(unittest.TestCase):
    def run_observer(self, *, fail_list=False, fail_view=False, existing_log_dir=False, config_extra=""):
        with tempfile.TemporaryDirectory() as root_dir:
            root = Path(root_dir)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            fake_gh = fake_bin / "gh"
            fake_gh.write_text(
                """#!/usr/bin/env bash
printf '%s\n' "$*" >> "$GH_ARGS_LOG"
if [[ "$*" == *"pr merge"* ]]; then
  touch "$MERGE_MARK"
  exit 99
fi
if [[ "$1" == api && "$*" == *"pulls?state=open&per_page=100"* ]]; then
  if [[ "${GH_FAIL_LIST:-0}" == 1 ]]; then
    echo 'list unavailable' >&2
    exit 7
  fi
  echo '[{"number":123,"state":"open","draft":false,"labels":[{"name":"automation:auto-merge"}],"head":{"sha":"aaaaaaaaaaaaaaaa","repo":{"full_name":"owner/repo"}},"base":{"ref":"main","repo":{"full_name":"owner/repo"}},"user":{"login":"aidabo"}}]'
  exit 0
fi
if [[ "$1" == api && "$*" == *"pulls/123/files"* ]]; then
  echo '[]'
  exit 0
fi
if [[ "$1" == api && "$*" == *"pulls/123"* ]]; then
  if [[ "${GH_FAIL_VIEW:-0}" == 1 ]]; then
    echo 'view unavailable' >&2
    exit 8
  fi
  echo '{"state":"open","draft":false,"base":{"ref":"main","repo":{"full_name":"owner/repo"}},"head":{"sha":"aaaaaaaaaaaaaaaa","ref":"branch","repo":{"full_name":"owner/repo"}},"labels":[{"name":"author:codex"}],"user":{"login":"aidabo"}}'
  exit 0
fi
if [[ "$1" == api ]]; then
  echo '[]'
  exit 0
fi
exit 98
""",
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            config = root / "config.local.sh"
            config.write_text(
                "REPOS=(\n"
                f"  \"fixture|owner/repo|{shlex.quote(str(root / 'src'))}|{shlex.quote(str(root / 'wt'))}\"\n"
                ")\n"
                f"STATE_DIR={shlex.quote(str(root / 'state'))}\n"
                f"REPORT_DIR={shlex.quote(str(root / 'reports'))}\n" + config_extra,
                encoding="utf-8",
            )
            log_dir = root / "logs"
            if existing_log_dir:
                log_dir.mkdir()
                log_dir.chmod(0o755)
            log_file = log_dir / "observe.jsonl"
            args_log = root / "gh-args.log"
            merge_mark = root / "merge-called"
            update_mark = root / "self-update-called"
            stub = root / "self-update-stub"
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$UPDATE_MARK"\n'
                            'printf "%s\\n" "${AGENT_WORKFLOW_SELF_UPDATE:-}" >> "$UPDATE_MARK.setting"\n', encoding="utf-8")
            stub.chmod(0o755)
            env = os.environ.copy()
            env.pop("AGENT_WORKFLOW_SELF_UPDATE", None)
            env.update({
                "AGENT_WORKFLOW_SELF_UPDATE_SCRIPT": str(stub),
                "UPDATE_MARK": str(update_mark),
                "PATH": f"{fake_bin}:{env['PATH']}",
                "CROSS_REVIEW_CONFIG": str(config),
                "AUTO_MERGE_OBSERVE_LOG": str(log_file),
                "MERGE_MARK": str(merge_mark),
                "GH_ARGS_LOG": str(args_log),
                "GH_FAIL_LIST": "1" if fail_list else "0",
                "GH_FAIL_VIEW": "1" if fail_view else "0",
            })
            result = subprocess.run([str(OBSERVER)], env=env, text=True, capture_output=True)
            self.update_calls = update_mark.read_text().splitlines() if update_mark.exists() else []
            setting = Path(str(update_mark) + ".setting")
            self.update_setting = setting.read_text().splitlines() if setting.exists() else []
            records = [json.loads(line) for line in log_file.read_text().splitlines()]
            log_mode = stat.S_IMODE(log_file.stat().st_mode)
            log_dir_mode = stat.S_IMODE(log_file.parent.stat().st_mode)
            return result, records, log_mode, log_dir_mode, merge_mark.exists(), args_log.read_text()

    def test_gate_result_is_logged_without_merging(self):
        result, records, log_mode, log_dir_mode, merge_called, gh_args = self.run_observer()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["kind"], "gate")
        self.assertEqual(records[0]["pr"], 123)
        self.assertEqual(records[0]["exit_code"], 2)
        self.assertFalse(merge_called)
        self.assertIn("pulls?state=open&per_page=100", gh_args)
        self.assertNotIn("pr list", gh_args)
        self.assertNotIn("pr view", gh_args)
        self.assertEqual(log_mode, 0o600)
        self.assertEqual(log_dir_mode, 0o700)

    def test_self_update_runs_once_for_this_checkout_at_the_end(self):
        result, *_ = self.run_observer()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.update_calls, [str(ROOT)])

    def test_self_update_setting_reaches_the_script(self):
        # config.local.sh の値（export しない）が、呼ばれるスクリプトへ渡る。書かなければ空（手動）
        self.run_observer(config_extra="AGENT_WORKFLOW_SELF_UPDATE=1\n")
        self.assertEqual(self.update_setting, ["1"])
        self.run_observer()
        self.assertEqual(self.update_setting, [""])

    def test_self_update_still_runs_when_observation_fails(self):
        result, *_ = self.run_observer(fail_list=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.update_calls, [str(ROOT)])

    def test_list_failure_is_logged_and_returns_nonzero(self):
        result, records, _log_mode, _log_dir_mode, merge_called, _gh_args = self.run_observer(fail_list=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(records[0]["kind"], "list_error")
        self.assertEqual(records[0]["pr"], 0)
        self.assertEqual(records[0]["exit_code"], 1)
        self.assertIn("list unavailable", records[0]["output"])
        self.assertFalse(merge_called)

    def test_gate_failure_is_distinguished_and_returns_nonzero(self):
        result, records, _log_mode, _log_dir_mode, merge_called, _gh_args = self.run_observer(fail_view=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(records[0]["kind"], "gate_error")
        self.assertEqual(records[0]["exit_code"], 1)
        self.assertIn("view unavailable", records[0]["output"])
        self.assertFalse(merge_called)

    def test_existing_log_directory_mode_is_unchanged(self):
        result, _records, _log_mode, log_dir_mode, _merge_called, _gh_args = self.run_observer(existing_log_dir=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(log_dir_mode, 0o755)


if __name__ == "__main__":
    unittest.main()
