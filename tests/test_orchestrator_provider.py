import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "src"))

import _live_env_guard  # noqa: E402,F401
from agent_workflow.workflow_config import load_workflow_config  # noqa: E402

AGENTS_YAML = """agents:
  - name: claude
    cli: claude
  - name: codex
    cli: codex
  - name: deepseek
    cli: deepseek
"""

# Records every call; behaves like an empty tmux server.
FAKE_TMUX = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_TMUX_LOG"
case "$1" in
  has-session) exit 1 ;;
  new-session) echo "%0" ;;
  split-window) n=$(cat "$FAKE_TMUX_LOG.n" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "$FAKE_TMUX_LOG.n"; echo "%$n" ;;
  list-panes) echo "%0" ;;
esac
exit 0
"""


class OrchestratorProviderTest(unittest.TestCase):
    """2026-12-30: each workspace (= project) picks its own @orch agent."""

    def test_config_key_defaults_to_all_and_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.yaml"
            self.assertEqual(load_workflow_config(path)["orchestrator_provider"], "all")
            path.write_text("orchestrator_provider: codex\n")
            self.assertEqual(load_workflow_config(path)["orchestrator_provider"], "codex")
            path.write_text("orchestrator_provider: gpt\n")
            with self.assertRaises(ValueError):
                load_workflow_config(path)

    def _start(self, workspace_config: str | None, *extra: str, agents_yaml: str = AGENTS_YAML) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            workspace = tmp / "project1"
            workspace.mkdir()
            (workspace / "agents.yaml").write_text(agents_yaml)
            if workspace_config is not None:
                (workspace / "workflow.yaml").write_text(workspace_config)
            bindir = tmp / "bin"
            bindir.mkdir()
            (bindir / "tmux").write_text(FAKE_TMUX)
            (bindir / "tmux").chmod(0o755)
            log = tmp / "tmux.log"
            env = {k: v for k, v in os.environ.items() if k not in {"TMUX", "AGENTS_YAML", "AGENT_WORKFLOW_CONFIG", "AGENT_WORKFLOW_STATE_ROOT"}}
            env.update({"PATH": f"{bindir}:{env.get('PATH', '')}", "FAKE_TMUX_LOG": str(log)})
            result = subprocess.run(
                [str(ROOT / "bin/agent-orchestrator-session"), "--workspace", str(workspace),
                 "--with-agents", "--detach", *extra],
                capture_output=True, text=True, env=env, timeout=30, check=False,
            )
            calls = log.read_text() if log.exists() else ""
            return result.returncode, calls, result.stderr

    @staticmethod
    def providers(calls: str) -> list[str]:
        return [line.split("@aw_provider ", 1)[1].split(" — ")[1] for line in calls.splitlines()
                if "set-option" in line and "@aw_provider" in line]

    def test_default_starts_every_cli_agent(self):
        code, calls, _ = self._start(None)
        self.assertEqual(code, 0)
        self.assertEqual(self.providers(calls), ["claude", "codex", "deepseek"])

    def test_workflow_yaml_picks_one_agent(self):
        code, calls, _ = self._start("orchestrator_provider: codex\n")
        self.assertEqual(code, 0)
        self.assertEqual(self.providers(calls), ["codex"])
        self.assertIn("AGENT_ORCHESTRATOR_PROVIDER codex", calls)

    def test_command_line_overrides_workflow_yaml(self):
        code, calls, _ = self._start("orchestrator_provider: codex\n", "--provider", "deepseek")
        self.assertEqual(code, 0)
        self.assertEqual(self.providers(calls), ["deepseek"])

    def test_provider_missing_from_agents_yaml_fails_before_tmux(self):
        code, calls, err = self._start("orchestrator_provider: codex\n", agents_yaml="agents:\n  - name: claude\n    cli: claude\n")
        self.assertEqual(code, 78)
        self.assertNotIn("new-session", calls)  # only the read-only has-session lookup ran
        self.assertIn("no agent", err)

    def test_quoted_cli_value_is_accepted(self):
        code, calls, _ = self._start("orchestrator_provider: codex\n",
                                     agents_yaml='agents:\n  - name: c\n    cli: "codex"\n')
        self.assertEqual(code, 0)
        self.assertEqual(self.providers(calls), ["codex"])

    def test_cli_outside_agents_list_does_not_count(self):
        code, calls, _ = self._start("orchestrator_provider: codex\n",
                                     agents_yaml="defaults:\n  cli: codex\nagents:\n  - name: claude\n    cli: claude\n")
        self.assertEqual(code, 78)
        self.assertNotIn("new-session", calls)

    def test_gemini_starts_through_the_provider_launcher(self):
        code, calls, _ = self._start(None, agents_yaml="agents:\n  - name: g\n    cli: gemini\n")
        self.assertEqual(code, 0)
        self.assertEqual(self.providers(calls), ["gemini"])
        self.assertIn("agent-orchestrator-provider gemini", calls)

    def test_custom_command_skips_the_launchable_check(self):
        # A providers.conf CLI the launcher does not know still starts when agents.yaml gives `command:`.
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "providers.conf"
            conf.write_text("claude claude - -\nqwen qwen - -\n")
            yaml = "agents:\n  - name: q\n    cli: qwen\n    command: qwen --yolo\n  - name: r\n    cli: qwen\n"
            os.environ["AGENT_WORKFLOW_PROVIDERS_CONF"] = str(conf)
            try:
                code, calls, err = self._start(None, agents_yaml=yaml)
            finally:
                del os.environ["AGENT_WORKFLOW_PROVIDERS_CONF"]
        self.assertEqual(code, 0)
        self.assertEqual(self.providers(calls), ["qwen"])
        self.assertIn("qwen --yolo", calls)
        self.assertIn("cannot launch it yet", err)            # the one without command: is still refused

    def test_invalid_values_stop_before_tmux(self):
        code, calls, _ = self._start(None, "--provider", "gpt")
        self.assertEqual(code, 64)
        self.assertEqual(calls, "")
        code, calls, err = self._start("orchestrator_provider: gpt\n")
        self.assertEqual(code, 78)
        self.assertNotIn("new-session", calls)


if __name__ == "__main__":
    unittest.main()
