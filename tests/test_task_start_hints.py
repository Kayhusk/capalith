"""Observable hint behavior for work and explicitly routed notices."""
from __future__ import annotations

import os
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from capalith.intake import scan_local_source
from capalith.settings import load_settings
from capalith.store import Store
from capalith.suggest import _suggest
from tests.helpers import isolated_environment
from tests.test_catalog import make_catalog_skill

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VECTOR = struct.pack('<384f', 1.0, *([0.0] * 383))
QUERY = struct.pack('<384f', .8, .6, *([0.0] * 382))


class TaskStartHintTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / 'catalog.sqlite3'
        self.config = self.root / 'settings.toml'
        self.configure('')
        self.environment = isolated_environment({
            'PATH': os.environ['PATH'], 'HOME': str(self.root),
            'XDG_CONFIG_HOME': str(self.root / 'config'),
            'XDG_DATA_HOME': str(self.root / 'data'),
            'XDG_CACHE_HOME': str(self.root / 'cache'),
            'CAPALITH_CONFIG': str(self.config),
        })

    def configure(self, text):
        if 'timeout_seconds' not in text:       # the default 2 seconds are not what these tests are about
            head, _, rest = text.partition('[suggestion]\n')
            text = head + '[suggestion]\ntimeout_seconds = 60\n' + rest
        self.config.write_text(text)
        self.config.chmod(0o600)

    def command(self, query):
        return subprocess.run(
            [sys.executable, '-m', 'capalith', 'suggest', '--db', str(self.database)],
            input=query, text=True, encoding="utf-8", errors="strict", capture_output=True, cwd=PROJECT_ROOT,
            env=self.environment, timeout=60,
        )

    def envelope(self, body):
        return 'From: builder@example\nTo: reviewer@example\nSent: synthetic\n---\n' + body

    def test_explicit_notices_are_silent_without_accessing_a_catalog(self):
        for body in ('Queue handoff: read the assigned row.',
                     'Watchdog reminder: record a progress update.',
                     'Continuity check (information only): no new assignment.',
                     'FYI: no action needed.'):
            for query in (body, self.envelope(body)):
                with self.subTest(query=query):
                    result = self.command(query)
                    self.assertEqual((0, '', ''), (result.returncode, result.stdout, result.stderr))
                    self.assertFalse(self.database.exists())

    def test_real_work_and_quoted_notice_examples_still_reach_search(self):
        for query in (
            self.envelope('Implement a queue inspector for the incident response team.'),
            'Write a parser for this example:\nQueue handoff: a sample notice.',
            'Build an envelope parser.\n' + self.envelope('Queue handoff: sample.'),
            'FYI: no action needed. Please implement the database migration.',
            'Urgent (marked by reviewer):\n' + self.envelope('Implement schema migrations.'),
        ):
            with self.subTest(query=query):
                result = self.command(query)
                self.assertEqual('', result.stdout)
                self.assertIn('suggestion_catalog_unavailable:', result.stderr)

    def test_queue_handoff_summaries_with_work_reach_search(self):
        body = ('Queue handoff: qitem-invented-1234 - check your queue. '
                'Summary: Design database schema migrations safely.')
        for query in (body, self.envelope(body),
                      'Urgent (marked by reviewer):\n' + self.envelope(body)):
            with self.subTest(query=query):
                self.assertIn('suggestion_catalog_unavailable:', self.command(query).stderr)

    def test_empty_envelope_or_summary_needs_no_catalog(self):
        for body in ('', 'Queue handoff: qitem-invented-1234 - check your queue. Summary: '):
            query = self.envelope(body) + '\n---\n↩ Reply: rig send reviewer@example "..."'
            with self.subTest(body=body):
                result = self.command(query)
                self.assertEqual((0, '', ''), (result.returncode, result.stdout, result.stderr))
                self.assertFalse(self.database.exists())

    def test_utf8_envelopes_are_read_independently_of_the_process_code_page(self):
        query = self.envelope('') + '\n---\n↩ Reply: synthetic 漢字 🧪'
        for codec in ('cp1252', 'ascii'):
            for hook in (False, True):
                with self.subTest(codec=codec, hook=hook):
                    payload = json.dumps({'hook_event_name': 'UserPromptSubmit', 'prompt': query},
                                         ensure_ascii=False) if hook else query
                    result = subprocess.run(
                        [sys.executable, '-X', 'utf8=0', '-m', 'capalith', 'suggest',
                         '--db', str(self.database), *(['--hook'] if hook else [])],
                        input=payload.encode('utf-8'), capture_output=True, cwd=PROJECT_ROOT,
                        env={**self.environment, 'PYTHONIOENCODING': codec}, timeout=60,
                    )
                    self.assertEqual((0, b'', b''), (result.returncode, result.stdout, result.stderr))
                    self.assertFalse(self.database.exists())

    def test_routing_headers_and_reply_lines_cannot_supply_hint_evidence(self):
        make_catalog_skill(self.root / 'skills', 'schema-helper',
                           description='Design database schema migrations safely.')
        with patch.dict(os.environ, self.environment, clear=True), patch(
            'capalith.semantic.embed_documents', side_effect=lambda texts: tuple(VECTOR for _ in texts)
        ), patch('capalith.store._semantic_query_vector', return_value=QUERY):
            store = Store(self.database)
            store.initialize()
            scan_local_source(store, store.add_local_source(self.root / 'skills').id)
            before = self.database.read_bytes()
            work = 'Design database schema migrations safely.'
            expected = _suggest(self.database, work, time.monotonic() + 5, None)['text']
            self.assertIn('schema-helper', expected)
            for body in ('thanks, received', 'check your queue', 'wake fired',
                         'Blocker qitem-invented-1234 resolved.'):
                query = ('From: schema-migrations@example\nTo: database-design@example\n'
                         'Sent: synthetic\n---\n' + body + '\n---\n'
                         '↩ Reply: rig send schema-migrations@example "..."')
                with self.subTest(body=body):
                    self.assertEqual('', _suggest(self.database, query, time.monotonic() + 5, None)['text'])
            for body in (work, 'Queue handoff: qitem-invented-1234 - check your queue. Summary: ' + work):
                query = self.envelope(body) + '\n---\n↩ Reply: rig send reviewer@example "..."'
                with self.subTest(body=body):
                    self.assertEqual(expected, _suggest(self.database, query, time.monotonic() + 5, None)['text'])
            self.assertEqual(expected, _suggest(self.database,
                self.envelope('thanks, received\n---\n↩ ' + work), time.monotonic() + 5, None)['text'])
            self.assertEqual(before, self.database.read_bytes())

    def test_review_prose_cannot_categorically_suppress_search_or_following_work(self):
        body = ('Review item has been accepted and closed. '
                'No edits or further checks are required. Keep the queue order.')
        owned = ("Lead: the group's review row is accepted and closed. "
                 'The design notes are filed, so no edits, extra checks, or documentation updates are needed. '
                 'Keep the existing queue order.')
        described = ('Review item has been accepted and closed. The design notes are filed. '
                     'No edits or further checks are required.')
        footer = '\n---\nReply: reply through the assigned row.'
        for query in (body, self.envelope(body) + footer, self.envelope(owned) + footer,
                      self.envelope(described) + footer):
            with self.subTest(query=query):
                value = self.command(query)
                self.assertEqual((0, ''), (value.returncode, value.stdout))
                self.assertIn('suggestion_catalog_unavailable:', value.stderr)
        for query in (self.envelope(body + ' Please implement the next migration.') + footer,
                      self.envelope(owned + ' Design the next schema.') + footer,
                      self.envelope(body + ' Please refactor the settings loader.') + footer,
                      self.envelope(body + '\nNext, investigate the failing deploy.') + footer,
                      self.envelope('Write a review-row parser. Example: ' + body) + footer):
            with self.subTest(query=query):
                self.assertIn('suggestion_catalog_unavailable:', self.command(query).stderr)

    def test_review_prose_with_many_blank_lines_reaches_search_without_gate_timeout(self):
        query = 'The review row is accepted and closed, no edits needed.' + '\n' * 16000 + 'End of status.'
        result = self.command(query)
        self.assertEqual((0, ''), (result.returncode, result.stdout))
        self.assertIn('suggestion_catalog_unavailable:', result.stderr)
        self.assertNotIn('suggestion_timeout:', result.stderr)

    def test_a_notice_inside_a_work_envelope_does_not_override_the_outer_task(self):
        query = self.envelope('Write a parser for these notices:\n' + self.envelope('Queue handoff: sample.'))
        self.assertIn('suggestion_catalog_unavailable:', self.command(query).stderr)

    def test_owner_can_disable_notice_patterns(self):
        self.configure('[suggestion]\noperational_patterns = []\n')
        result = self.command('Queue handoff: inspect the row.')
        self.assertIn('suggestion_catalog_unavailable:', result.stderr)

    def test_bad_notice_pattern_is_a_redacted_settings_diagnostic(self):
        self.configure('[suggestion]\noperational_patterns = ["(?P<private-fixture"]\n')
        result = self.command('a work task')
        self.assertEqual('', result.stdout)
        self.assertIn('suggestion.operational_patterns', result.stderr)
        self.assertNotIn('private-fixture', result.stderr)

    def test_excessively_nested_pattern_is_also_a_handled_settings_error(self):
        self.configure('[suggestion]\noperational_patterns = ["' + '(' * 1000 + '"]\n')
        result = self.command('a work task')
        self.assertEqual((0, ''), (result.returncode, result.stdout))
        self.assertIn('settings_error: invalid suggestion.operational_patterns', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_slow_owner_pattern_remains_inside_the_worker_deadline(self):
        self.configure('[suggestion]\noperational_patterns = ["(a+)+$"]\ntimeout_seconds = 0.3\n')
        started = time.monotonic()
        result = self.command('a' * 40 + '!')
        self.assertEqual((0, ''), (result.returncode, result.stdout))
        self.assertIn('suggestion_timeout:', result.stderr)
        self.assertLess(time.monotonic() - started, 3)

    def test_default_confidence_emits_a_real_free_hint_and_owner_settings_still_win(self):
        make_catalog_skill(self.root / 'skills', 'schema-helper',
                           description='Design database schema migrations safely.')
        with patch.dict(os.environ, self.environment, clear=True), patch(
            'capalith.semantic.embed_documents', side_effect=lambda texts: tuple(VECTOR for _ in texts)
        ), patch('capalith.store._semantic_query_vector', return_value=QUERY):
            store = Store(self.database)
            store.initialize()
            scan_local_source(store, store.add_local_source(self.root / 'skills').id)
            before = self.database.read_bytes()
            output = _suggest(self.database, 'Design database schema migrations for deployment', time.monotonic() + 5, None)
            self.assertIn('good:', output['text'])
            self.assertIn('schema-helper', output['text'])
            self.assertIsNone(output['receipt'])
            self.assertEqual(before, self.database.read_bytes())
            for threshold in (0.0, 0.9):
                self.configure(f'[answer]\ngood_from = {threshold}\n')
                self.assertEqual('', _suggest(self.database, 'Design database schema migrations for deployment', time.monotonic() + 5, None)['text'])

    def test_other_model_profile_does_not_inherit_bge_confidence_and_owner_can_calibrate_it(self):
        self.configure('[semantic]\nprofile = "arctic-embed-s"\n')
        with patch.dict(os.environ, self.environment, clear=True):
            self.assertEqual(0.0, load_settings()['answer']['good_from'])
            self.configure('[semantic]\nprofile = "arctic-embed-s"\n[answer]\ngood_from = 0.85\n')
            self.assertEqual(0.85, load_settings()['answer']['good_from'])


if __name__ == '__main__':
    unittest.main()
