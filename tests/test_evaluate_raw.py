"""The measurement boundary must preserve blind scoring and requested modes."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if os.name != "posix":
    raise unittest.SkipTest("the existing measurement tool uses POSIX resource controls")

from tools.evaluate import raw_cases, raw_environment, raw_main


class RawEvaluationTests(unittest.TestCase):
    def test_prompt_only_input_preserves_order(self):
        cases = [{"id": "a", "query": "repair the app"}, {"id": "b", "query": "check your queue"}]
        self.assertEqual(raw_cases({"cases": cases}), cases)

    def test_expected_answers_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "labels"):
            raw_cases({"cases": [{"id": "a", "query": "a task", "acceptable_skills": ["some-skill"]}]})

    def test_duplicate_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "unique"):
            raw_cases({"cases": [{"id": "a", "query": "one"}, {"id": "a", "query": "two"}]})

    def test_free_run_cannot_inherit_paid_ranking(self):
        with patch.dict(os.environ, {"CAPALITH_RANKING": "typesafe", "TYPESAFE_API_KEY": "dummy",
                                    "CAPALITH_RANKING_CONFIG": "/owner/transport.json",
                                    "PYTHONPATH": "/adapter:relative"}, clear=True):
            env = raw_environment(Path("/candidate"), "free", Path("/settings.toml"), None)
        self.assertNotIn("CAPALITH_RANKING", env)
        self.assertNotIn("TYPESAFE_API_KEY", env)
        self.assertNotIn("CAPALITH_RANKING_CONFIG", env)
        self.assertEqual(env["PYTHONPATH"], "/candidate:/adapter")
        self.assertEqual(env["CAPALITH_CONFIG"], "/settings.toml")

    def test_explicit_ai_transport_is_forwarded_without_reading_it(self):
        with patch.dict(os.environ, {}, clear=True):
            env = raw_environment(Path("/candidate"), "ai", None, Path("/owner/transport.json"))
        self.assertEqual(env["CAPALITH_RANKING_CONFIG"], "/owner/transport.json")
        self.assertNotIn("TYPESAFE_API_KEY", env)

    def test_missing_ai_credentials_fail_before_measurement(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cases = root / "prompts.json"
            cases.write_text(json.dumps({"cases": [{"id": "a", "query": "task"}]}))
            output = root / "result.json"
            with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    raw_main(["--raw", "--repo", str(root), "--database", str(root / "db"),
                              "--cases", str(cases), "--output", str(output), "--modes", "ai"])
            self.assertEqual(error.exception.code, 2)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
