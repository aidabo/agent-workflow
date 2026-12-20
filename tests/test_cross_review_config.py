import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _live_env_guard  # noqa: E402,F401  detach from a live agent-workflow session first


ROOT = Path(__file__).resolve().parents[1]


class CrossReviewConfigTests(unittest.TestCase):
    def run_model(self, launcher_model, *, environment_model=None, local_model=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher = root / "deepseek"
            launcher.write_text(f"export ANTHROPIC_MODEL={launcher_model}\n", encoding="utf-8")
            local_config = root / "config.local.sh"
            local_config.write_text(
                f'DEEPSEEK_MODEL="{local_model}"\n' if local_model else "",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.pop("DEEPSEEK_MODEL", None)
            if environment_model:
                env["DEEPSEEK_MODEL"] = environment_model
            env["CROSS_REVIEW_CONFIG"] = str(local_config)
            env["TEST_LAUNCHER"] = str(launcher)
            result = subprocess.run(
                ["bash", "-c", (
                    f'source "{ROOT / "cross-review/config.sh"}"; '
                    'source "$TEST_LAUNCHER"; apply_deepseek_model_override; '
                    'printf "%s\\n" "$ANTHROPIC_MODEL"'
                )],
                env=env, check=True, capture_output=True, text=True,
            )
            return result.stdout.strip()

    def test_unset_override_preserves_launcher_model(self):
        self.assertEqual(self.run_model("launcher-model"), "launcher-model")

    def test_environment_override_replaces_launcher_model(self):
        self.assertEqual(self.run_model("launcher-model", environment_model="env-model"), "env-model")

    def test_local_config_override_takes_precedence(self):
        self.assertEqual(
            self.run_model("launcher-model", environment_model="env-model", local_model="local-model"),
            "local-model",
        )


if __name__ == "__main__":
    unittest.main()
