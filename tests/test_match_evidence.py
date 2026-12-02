from __future__ import annotations

import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capalith import answer
from capalith.intake import scan_local_source
from capalith.settings import SettingsError, _validate_answer, defaults
from capalith.store import Store
from tests.test_answer import FakeStore, candidate, result
from tests.test_catalog import make_catalog_skill


class MatchEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.config = {**defaults()["answer"], "good_from": 0.70}

    def record(self, name, description, query, *, name_hits=1, description_hits=1,
               frequency=None, descriptions=10, words=()):
        item = candidate(name, description=description, name_hits=name_hits,
                         description_hits=description_hits, similarity=0.9, words=words)
        record = result([item], query=query)
        record["lexical"] = {"description_count": descriptions,
                             "description_frequency": frequency or {}}
        return record

    def test_digits_and_single_letters_cannot_confirm_a_semantic_match(self):
        for token in ("0", "12", "s", "x"):
            with self.subTest(token=token):
                record = self.record("tool-" + token, "Work with " + token,
                                     "status " + token + " confirmed", words=(token,))
                self.assertNotEqual("good", answer.judge(record, self.config)[0])

    def test_hidden_words_in_names_do_not_bypass_the_evidence_rule(self):
        record = self.record("use-tools", "Instructions", "use it now",
                             description_hits=0, words=("use",))
        self.assertNotEqual("good", answer.judge(record, self.config)[0])

    def test_common_description_words_do_not_confirm_even_when_in_a_name(self):
        record = self.record("launch-status", "Launch status tooling",
                             "launch status confirmed", frequency={"launch": 8, "status": 8},
                             words=("launch", "status"))
        self.assertNotEqual("good", answer.judge(record, self.config)[0])
        record["lexical"]["description_frequency"] = {"launch": 1, "status": 1}
        self.assertEqual("good", answer.judge(record, self.config)[0])

    def test_one_distinctive_topic_word_is_not_a_confirmed_task(self):
        record = self.record("schema-tools", "Database schema tools", "schema is ready",
                             words=("schema",))
        self.assertNotEqual("good", answer.judge(record, self.config)[0])

    def test_two_distinctive_terms_still_confirm_and_exact_name_ignores_filters(self):
        record = self.record("schema-migration", "Database schema migration", "write schema migration",
                             name_hits=2, words=("schema", "migration"))
        self.assertEqual("good", answer.judge(record, self.config)[0])
        record = self.record("s-2", "Uninformative", "s 2", words=("s", "2"))
        self.assertEqual("exact", answer.judge(record, self.config)[0])

    def test_short_explanation_omits_uninformative_matches_but_full_record_keeps_them(self):
        record = self.record("schema-migration", "Schema migration 12 s launch", "schema migration 12 s launch",
                             name_hits=2, words=("12", "s", "launch", "schema", "migration"),
                             frequency={"launch": 8})
        before = copy.deepcopy(record)
        with patch("capalith.answer.load_settings", return_value={"answer": self.config}):
            shaped = answer.shape(FakeStore([]), record, "short")
        self.assertEqual("good", shaped["status"])
        self.assertNotIn("'12'", shaped["candidates"][0]["why"])
        self.assertNotIn("'s'", shaped["candidates"][0]["why"])
        self.assertNotIn("'launch'", shaped["candidates"][0]["why"])
        self.assertIn("'schema'", shaped["candidates"][0]["why"])
        self.assertEqual(before, record)

    def test_frequency_counts_only_distinct_scoped_skills(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, bundle, description in (
                ("one", "a", "Launch schema tasks"),
                ("one", "b", "Launch schema tasks"),
                ("two", "two", "Launch records"),
                ("three", "three", "Inspect records"),
            ):
                make_catalog_skill(root / "first", name, bundle_path=bundle, description=description)
            make_catalog_skill(root / "second", "four", description="Launch schema tasks")
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            first = store.add_local_source(root / "first")
            second = store.add_local_source(root / "second")
            environment = {"CAPALITH_SEMANTIC_MODEL": "/missing-test-model", "CAPALITH_RANKING": ""}
            with patch.dict(os.environ, environment):
                scan_local_source(store, first.id)
                scan_local_source(store, second.id)
                scoped = store.discover("launch schema", source_ids=(first.id,))
                both = store.discover("launch schema")
            self.assertEqual(3, scoped["lexical"]["description_count"])
            self.assertEqual({"launch": 2, "schema": 1}, scoped["lexical"]["description_frequency"])
            self.assertEqual(4, both["lexical"]["description_count"])
            self.assertEqual({"launch": 3, "schema": 2}, both["lexical"]["description_frequency"])

    def test_invalid_evidence_settings_are_rejected(self):
        for key, values in (
            ("min_word_length", (0, -1)),
            ("good_min_terms", (0, -1)),
            ("common_description_min_skills", (0, -1)),
            ("max_description_frequency", (-0.1, 1.1)),
        ):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(SettingsError):
                    _validate_answer({**self.config, key: value})


if __name__ == "__main__":
    unittest.main()
