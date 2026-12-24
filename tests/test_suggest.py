from __future__ import annotations

from tests.helpers import exchange_deadline_when, isolated_environment, process_running

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from capalith.intake import scan_local_source
from capalith.store import Store
from capalith.suggest import command
from tests.helpers import make_skill


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROVIDER = '''
import os, time
from pathlib import Path
def call(body, *, timeout, **context):
    root = Path(context["root"])
    with (root / "calls").open("a") as out:
        out.write("call\\n")
    if context["mode"] == "hang":
        (root / "pid.part").write_text(str(os.getpid()))
        os.replace(root / "pid.part", root / "pid")
        time.sleep(120)
        with (root / "calls").open("a") as out:
            out.write("woke\\n")
    criteria = body["questions"]["which"]["criteria"]
    chosen = "zeta"
    mode = context["mode"]
    if mode == "abstain" and "__none_applies__" in criteria:
        chosen = "__none_applies__"
    values = {name: .001 for name in criteria}
    values[chosen] = 1 - .001 * (len(values) - 1)
    if mode == "uncertain":
        values = {name: .5 / (len(values) - 1) for name in criteria}
        values[chosen] = .5
    if mode == "close" and "__none_applies__" not in criteria:
        values = {"alpha": .03, "beta": .48, "zeta": .49}
    return {"model": body["model"], "answers": {"which": {
        "type": "choice", "choice": max(values, key=values.get), "probabilities": values}}}
'''


class SuggestTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in ("alpha", "beta", "zeta"):
            make_skill(self.root / "skills", name)
        self.database = self.root / "catalog.sqlite3"
        store = Store(self.database)
        store.initialize()
        source = store.add_local_source(self.root / "skills")
        scan_local_source(store, source.id)
        self.config = self.root / "settings.toml"
        self.configure()
        self.environment = isolated_environment({
            "PATH": os.environ["PATH"], "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "config"), "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"), "CAPALITH_CONFIG": str(self.config),
        })

    def configure(self, extra=""):
        if "timeout_seconds" not in extra:      # the default 2 seconds are not what these tests are about
            head, _, rest = extra.partition("[suggestion]\n")
            extra = head + "[suggestion]\ntimeout_seconds=60\n" + rest
        self.config.write_text("[semantic]\nenabled=false\n" + extra)
        self.config.chmod(0o600)

    def run_command(self, task, *args):
        return subprocess.run(
            [sys.executable, "-m", "capalith", "suggest", "--db", str(self.database), *args],
            input=task, text=True, encoding="utf-8", errors="strict", capture_output=True, cwd=PROJECT_ROOT,
            env=self.environment, timeout=60,
        )

    def provider(self, mode="strong"):
        (self.root / "suggest_fixture.py").write_text(PROVIDER)
        pointer = self.root / "ranking.json"
        pointer.write_text(json.dumps({
            "transport": "suggest_fixture:call", "context": {"mode": mode, "root": str(self.root)},
            "cache_dir": str(self.root / "ranking-cache"), "timeout_seconds": 15,
        }))
        pointer.chmod(0o600)
        self.environment.update({"CAPALITH_RANKING_CONFIG": str(pointer), "PYTHONPATH": str(self.root)})

    def prime_cache(self, query="a synthetic task"):
        with patch.dict(os.environ, self.environment, clear=True):
            return Store(self.database, read_only=True).discover(query)

    def test_configured_provider_is_never_called_on_default_cache_miss(self):
        self.provider()
        result = self.run_command("a synthetic task")
        self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
        self.assertFalse((self.root / "calls").exists())

    def test_cached_confident_ai_is_reused_without_new_requests(self):
        self.provider()
        record = self.prime_cache()
        self.assertEqual("ai", record["ranking"]["path"])
        before = (self.root / "calls").read_bytes()
        result = self.run_command("a synthetic task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("good:", result.stdout)
        self.assertIn("zeta", result.stdout)
        self.assertEqual(before, (self.root / "calls").read_bytes())

    def test_uncertain_close_and_abstaining_ai_are_silent(self):
        for mode in ("uncertain", "close", "abstain"):
            with self.subTest(mode=mode):
                self.provider(mode)
                self.prime_cache()
                before = (self.root / "calls").read_bytes()
                result = self.run_command("a synthetic task")
                self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
                self.assertEqual(before, (self.root / "calls").read_bytes())

    def test_fresh_ai_requires_the_owner_suggestion_opt_in(self):
        self.provider()
        self.configure("[suggestion]\nallow_paid=true\ntimeout_seconds=60\n")
        result = self.run_command("a new synthetic task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("good:", result.stdout)
        self.assertEqual(["call", "call"], (self.root / "calls").read_text().splitlines())

    def test_timeout_kills_the_nested_provider_without_partial_output_or_retry(self):
        self.provider("hang")
        self.configure("[suggestion]\nallow_paid=true\ntimeout_seconds=60\n")
        output, diagnostics = io.StringIO(), io.StringIO()
        started = time.monotonic()
        # The budget runs out while the provider hangs, however long it took to start.
        with patch.dict(os.environ, self.environment, clear=True), \
                exchange_deadline_when((self.root / "pid").exists) as asked:
            code = command(["--db", str(self.database)], io.StringIO("a new synthetic task"), output, diagnostics)
        self.assertEqual(1, len(asked))
        self.assertTrue(started + 60 <= asked[0] <= time.monotonic() + 60, "the setting is the budget")
        self.assertEqual((0, ""), (code, output.getvalue()))
        self.assertIn("time budget", diagnostics.getvalue())
        self.assertEqual(["call"], (self.root / "calls").read_text().splitlines(), "one call, ended before it woke")
        pid = int((self.root / "pid").read_text())
        # An adopted zombie can await its new parent's reap; it must not be running. The kill itself is not instant.
        limit = time.monotonic() + 30
        while process_running(pid) and time.monotonic() < limit:
            time.sleep(0.05)
        self.assertFalse(process_running(pid))

    def test_input_and_worker_output_are_bounded(self):
        self.configure("[suggestion]\nmax_input_bytes=8\n")
        result = self.run_command("zeta" * 10)
        self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
        self.configure("[suggestion]\nmax_output_bytes=16\n")
        result = self.run_command("zeta")
        self.assertEqual(0, result.returncode)
        self.assertEqual("", result.stdout)

    def test_invalid_budgets_are_configuration_errors(self):
        for field in ("timeout_seconds", "max_input_bytes", "max_output_bytes"):
            with self.subTest(field=field):
                self.configure("[suggestion]\n" + field + "=0\n")
                result = self.run_command("zeta")
                self.assertEqual(0, result.returncode)
                self.assertEqual("", result.stdout)
                self.assertIn("suggestion." + field, result.stderr)

    def test_bad_hook_wiring_cannot_return_the_prompt_blocking_exit_code(self):
        result = self.run_command("zeta", "--unknown-synthetic-option")
        self.assertEqual(0, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertIn("unrecognized arguments", result.stderr)

    def test_exact_match_is_short_and_catalog_stays_read_only(self):
        before = self.database.read_bytes()
        result = self.run_command("zeta")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("exact:", result.stdout)
        self.assertIn("zeta", result.stdout)
        self.assertIn(str(self.root / "skills/zeta/SKILL.md"), result.stdout)
        self.assertLess(len(result.stdout), 1500)
        self.assertEqual(before, self.database.read_bytes())

    def test_utf8_hint_text_survives_a_non_utf8_process_code_page(self):
        description = 'Unicode guidance for 漢字 🧪 café.'
        (self.root / 'skills/zeta/SKILL.md').write_text(
            '---\nname: zeta\ndescription: ' + description + '\n---\n', encoding='utf-8')
        with patch.dict(os.environ, self.environment, clear=True):
            store = Store(self.database)
            scan_local_source(store, store.list_sources()[0].id)
        query = 'From: synthetic\nTo: synthetic\nSent: synthetic\n---\nzeta\n---\n↩ Reply: 漢字 🧪'
        for codec in ('cp1252', 'ascii'):
            for prompt, hook in (('zeta', False), (query, False), (query, True)):
                with self.subTest(codec=codec, hook=hook, envelope=prompt == query):
                    payload = json.dumps({'hook_event_name': 'UserPromptSubmit', 'prompt': prompt},
                                         ensure_ascii=False) if hook else prompt
                    result = subprocess.run(
                        [sys.executable, '-X', 'utf8=0', '-m', 'capalith', 'suggest',
                         '--db', str(self.database), *(['--hook'] if hook else [])],
                        input=payload.encode('utf-8'), capture_output=True, cwd=PROJECT_ROOT,
                        env={**self.environment, 'PYTHONIOENCODING': codec}, timeout=60,
                    )
                    self.assertEqual((0, b''), (result.returncode, result.stderr))
                    self.assertIn('exact:', result.stdout.decode('utf-8'))
                    self.assertIn(description, result.stdout.decode('utf-8'))

    def test_utf8_argument_diagnostics_survive_a_non_utf8_process_code_page(self):
        option = '--未知🧪'
        result = subprocess.run(
            [sys.executable, '-X', 'utf8=0', '-m', 'capalith', 'suggest',
             '--db', str(self.database), option],
            input=b'zeta', capture_output=True, cwd=PROJECT_ROOT,
            env={**self.environment, 'PYTHONIOENCODING': 'cp1252'}, timeout=60,
        )
        self.assertEqual((0, b''), (result.returncode, result.stdout))
        self.assertIn(option, result.stderr.decode('utf-8'))
        self.assertNotIn('Traceback', result.stderr.decode('utf-8'))

    def test_invalid_utf8_on_real_stdin_is_a_redacted_input_diagnostic(self):
        result = subprocess.run(
            [sys.executable, '-X', 'utf8=0', '-m', 'capalith', 'suggest', '--db', str(self.database)],
            input=b'\xffprivate-input-detail', capture_output=True, cwd=PROJECT_ROOT,
            env={**self.environment, 'PYTHONIOENCODING': 'cp1252'}, timeout=60,
        )
        self.assertEqual((0, b''), (result.returncode, result.stdout))
        self.assertTrue(result.stderr.startswith(b'suggestion_invalid_input:'), result.stderr)
        self.assertNotIn(b'private-input-detail', result.stderr)

    def test_suggestion_omits_unranked_redirect_additions(self):
        skill = self.root / "skills/zeta/SKILL.md"
        skill.write_text("---\nname: zeta\ndescription: For zeta use alpha.\n---\n")
        store = Store(self.database)
        scan_local_source(store, store.list_sources()[0].id)
        result = self.run_command("zeta")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("exact:", result.stdout)
        self.assertNotIn("read: " + str(self.root / "skills/alpha/SKILL.md"), result.stdout)

    def test_optional_usage_counts_searches_without_task_text_or_paths(self):
        self.configure("[usage]\nenabled=true\n")
        result = self.run_command("zeta")
        self.assertEqual(0, result.returncode, result.stderr)
        log = self.root / "data/capalith/usage/usage.jsonl"
        record = json.loads(log.read_text())
        self.assertEqual(("suggest", "exact"), (record["tool"], record["status"]))
        self.assertNotIn("zeta", log.read_text())
        self.assertNotIn(str(self.root), log.read_text())

    def test_uncertain_search_is_silent(self):
        result = self.run_command("plan an unrelated task")
        self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))

    def test_both_hosts_user_prompt_submit_contracts(self):
        for payload in (
            {"hook_event_name": "UserPromptSubmit", "prompt": "zeta", "session_id": "synthetic"},
            {"hook_event_name": "UserPromptSubmit", "prompt": "zeta", "turn_id": "synthetic"},
        ):
            with self.subTest(payload=payload):
                result = self.run_command(json.dumps(payload), "--hook")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("exact:", result.stdout)
                self.assertNotIn("decision", result.stdout)

    def test_invalid_or_empty_input_never_adds_context_or_blocks(self):
        for task, args in (("", []), ("not json", ["--hook"]),
                           (json.dumps({"prompt": 3}), ["--hook"]),
                           (json.dumps({"hook_event_name": "Stop", "prompt": "zeta"}), ["--hook"])):
            with self.subTest(task=task):
                result = self.run_command(task, *args)
                self.assertEqual(0, result.returncode)
                self.assertEqual("", result.stdout)

    def test_missing_catalog_does_not_create_or_scan(self):
        self.database = self.root / "missing.sqlite3"
        result = self.run_command("zeta")
        self.assertEqual(0, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertFalse(self.database.exists())
        self.assertIn("prepare a catalog", result.stderr)

    def test_diagnostics_distinguish_catalog_timeout_output_and_task_token(self):
        missing = self.run_command("zeta", "--db", str(self.root / "absent.sqlite3"))
        self.assertTrue(missing.stderr.startswith("suggestion_catalog_unavailable:"), missing.stderr)
        self.configure("[suggestion]\ntimeout_seconds=0.000001\n")
        timed = self.run_command("zeta")
        self.assertTrue(timed.stderr.startswith("suggestion_timeout:"), timed.stderr)
        self.configure("[suggestion]\nmax_output_bytes=16\n")
        output = self.run_command("zeta")
        self.assertTrue(output.stderr.startswith("suggestion_output_limit:"), output.stderr)
        self.configure()
        token = self.run_command("zeta", "--task-id", "private-token-value")
        self.assertTrue(token.stderr.startswith("suggestion_invalid_task:"), token.stderr)
        self.assertNotIn("private-token-value", token.stderr)
        for result in (missing, timed, output, token):
            self.assertEqual((0, ""), (result.returncode, result.stdout))

    def test_invalid_worker_encoding_is_a_response_error(self):
        for response in (b"\xffprivate-worker-detail", b"not json"):
            with self.subTest(response=response), patch.dict(os.environ, self.environment, clear=True):
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch("capalith.ranking._exchange", return_value=subprocess.CompletedProcess(
                    [], 0, response, b""
                )):
                    code = command(["--db", str(self.database)], io.StringIO("zeta"), stdout, stderr)
                self.assertEqual((0, ""), (code, stdout.getvalue()))
                self.assertTrue(stderr.getvalue().startswith("suggestion_invalid_response:"), stderr.getvalue())
                self.assertNotIn("private-worker-detail", stderr.getvalue())

    def test_invalid_stdin_encoding_remains_an_input_error(self):
        with patch.dict(os.environ, self.environment, clear=True):
            stdout, stderr = io.StringIO(), io.StringIO()
            with io.TextIOWrapper(io.BytesIO(b"\xffprivate-input-detail"), encoding="utf-8") as stdin:
                code = command(["--db", str(self.database)], stdin, stdout, stderr)
            self.assertEqual((0, ""), (code, stdout.getvalue()))
            self.assertTrue(stderr.getvalue().startswith("suggestion_invalid_input:"), stderr.getvalue())
            self.assertNotIn("private-input-detail", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
