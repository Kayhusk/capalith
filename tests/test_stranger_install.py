from __future__ import annotations

import os
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.check_stranger_install import ROOT, check, environment, install_passes, instructions, run

WHEEL = Path("dist") / "capalith-0.0.0-py3-none-any.whl"


class StrangerInstallTests(unittest.TestCase):
    def test_both_readme_install_blocks_use_the_published_package_name(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        command = ["uv", "tool", "install", "--python", "3.11", "capalith"]
        self.assertEqual([command], instructions(text)["install"])
        blocks = [line.split() for line in text.splitlines() if line.strip().startswith("uv tool install ")]
        self.assertEqual([command, command], blocks)

    def test_the_candidate_pass_replaces_only_the_package_name(self):
        expected = json.loads((ROOT / "tools/stranger-install.json").read_text(encoding="utf-8"))["install"]
        commands = instructions((ROOT / "README.md").read_text(encoding="utf-8"))["install"]
        start = ["uv", "tool", "install", "--python", "3.11"]
        public = ("release", [[*start, "capalith"]])      # the README's own words
        self.assertEqual([public, ("candidate", [[*start, str(WHEEL)]])], install_passes(commands, expected, WHEEL))
        self.assertEqual([public], install_passes(commands, expected, None))

    def test_any_other_install_command_stops_the_check_before_anything_runs(self):
        start = ["uv", "tool", "install", "--python", "3.11"]
        old_wheel = "https://github.com/Kayhusk/capalith/releases/download/v0.2.4/capalith-0.2.4-py3-none-any.whl"
        wrong = {operand: [[*start, operand]] for operand in (
            "capalith-mcp", "capalit", "Capalith", "capalith==0.2.4", "capalith[extra]", "./capalith", ".", old_wheel)}
        wrong["option after the name"] = [[*start, "capalith", "--force"]]
        wrong["second command"] = [[*start, "capalith"], [*start, "capalith"]]
        # The last word is right in all of these; another one is not.
        wrong["extra dependency"] = [[*start, "--with", "requests", "capalith"]]
        wrong["another source"] = [[*start, "--from", "capalith-mcp", "capalith"]]
        wrong["second package"] = [[*start, "other", "capalith"]]
        wrong["another Python"] = [["uv", "tool", "install", "--python", "3.12", "capalith"]]
        wrong["pip"] = [["pip", "install", "capalith"]]
        for label, commands in wrong.items():
            for wheel in (WHEEL, None):
                with self.subTest(label, wheel=wheel), tempfile.TemporaryDirectory() as folder, \
                     patch("tools.check_stranger_install.instructions", return_value={"install": commands}), \
                     patch("tools.check_stranger_install.run") as runner:
                    with self.assertRaisesRegex(ValueError, "must be exactly: uv tool install --python 3.11 capalith"):
                        check(Path(folder) / "run", wheel)
                    runner.assert_not_called()

    def piped_output(self, payload: bytes):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            child = root / "client.py"
            child.write_text("import os\nos.write(1, " + repr(payload) + ")\n", encoding="utf-8")
            parent = (
                "import json,sys; from pathlib import Path; "
                "from tools.check_stranger_install import environment,run; "
                f"root=Path({str(root)!r}); env=environment(root/'child'); "
                "assert 'PYTHONUTF8' not in env and 'PYTHONIOENCODING' not in env; "
                f"text=run([sys.executable,{str(child)!r}],cwd=root,env=env,timeout=10); "
                "print('RESULT:'+json.dumps(text))"
            )
            env = environment(root / "parent")
            # Only the runner's own piped stream uses the Windows code page.
            env["PYTHONIOENCODING"] = "cp1252"
            done = subprocess.run([sys.executable, "-c", parent], cwd=ROOT, env=env,
                                  capture_output=True, timeout=20)
            self.assertEqual(0, done.returncode, done.stderr.decode("utf-8", errors="replace"))
            output = done.stdout.decode("cp1252")
            value = next(line.removeprefix("RESULT:") for line in output.splitlines() if line.startswith("RESULT:"))
            return output, json.loads(value)

    def test_unicode_connection_status_survives_a_cp1252_log_pipe(self):
        output, value = self.piped_output("Status: ✔ Connected\n".encode("utf-8"))
        self.assertIn("Connected", output)
        self.assertEqual("Status: ✔ Connected\n", value)

    def test_non_utf8_child_diagnostic_does_not_crash_the_runner(self):
        output, value = self.piped_output(b"caf\xe9\nStatus: Connected\n")
        self.assertIn("Status: Connected", output)
        self.assertIn("Status: Connected", value)
        self.assertIn("caf", output)

    def test_public_readme_edits_are_the_commands_that_will_execute(self):
        original = (ROOT / "README.md").read_text(encoding="utf-8")
        # A broken instruction must reach the subprocess, not be silently fixed
        # by another copy of the intended command in the check.
        edited = original.replace("capalith-model verify\n", "capalith-model wrong-command\n")
        commands = instructions(edited)
        self.assertIn(["capalith-model", "wrong-command"], commands["model"])
        with tempfile.TemporaryDirectory() as folder:
            with patch("tools.check_stranger_install.shutil.which", return_value="/fake/capalith-model"), \
                 patch("tools.check_stranger_install.subprocess.run") as process:
                process.return_value = subprocess.CompletedProcess([], 2, stdout="unknown command\n")
                with self.assertRaises(subprocess.CalledProcessError):
                    run(commands["model"][-1], cwd=Path(folder), env={"PATH": folder}, timeout=1)
                self.assertEqual(["/fake/capalith-model", "wrong-command"], process.call_args.args[0])

    def test_missing_or_ambiguous_documentation_cannot_pass(self):
        original = (ROOT / "README.md").read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "exactly one marked model block"):
            instructions(original.replace("<!-- stranger-install:model -->", ""))
        with self.assertRaises(ValueError):
            instructions(original + "\n<!-- stranger-install:check -->\n```bash\ntrue\n```\n")

    def test_authentication_and_host_configuration_are_not_inherited(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "ANTHROPIC_API_KEY": "test-only-not-a-key", "OPENAI_API_KEY": "test-only-not-a-key",
            "CAPALITH_RANKING_CONFIG": "outside", "PYTHONPATH": "outside", "CLAUDE_CONFIG_DIR": "outside"
        }):
            root = Path(folder).resolve()
            env = environment(root)
            for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CAPALITH_RANKING_CONFIG", "PYTHONPATH"):
                self.assertNotIn(key, env)
            for key in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME",
                        "XDG_CACHE_HOME", "XDG_DATA_HOME", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR", "TEMP"):
                self.assertTrue(Path(env[key]).is_relative_to(root), key)


if __name__ == "__main__":
    unittest.main()
