"""Declared purpose outranks incidental instructions without losing body lookup."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capalith.intake import scan_local_source
from capalith.store import Store
from tests.helpers import isolated_environment
from tests.test_catalog import make_catalog_skill


class MetadataSearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = self.root / 'settings.toml'
        self.config.write_text('[semantic]\nenabled = false\n')
        self.config.chmod(0o600)
        self.environment = patch.dict(os.environ, isolated_environment({
            'HOME': str(self.root), 'CAPALITH_CONFIG': str(self.config),
        }), clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.store = Store(self.root / 'catalog.sqlite3')
        self.store.initialize()

    def prepare(self, folder='skills'):
        source = self.store.add_local_source(self.root / folder)
        scan_local_source(self.store, source.id)
        return source

    def test_declared_purpose_precedes_incidental_body_and_pages_remain_complete(self):
        make_catalog_skill(self.root/'skills', 'ledger-tool',
                           description='Compare ledger transactions and reconcile balances.',
                           body='Unrelated implementation details. ' * 1000)
        make_catalog_skill(self.root/'skills', 'incidental', description='Render charts.',
                           body='Please compare ledger transactions and reconcile balances before closing monthly books.')
        self.prepare()
        query = 'Please compare ledger transactions and reconcile balances before closing monthly books'
        first = self.store.discover(query, limit=1)
        self.assertEqual('ledger-tool', first['candidates'][0]['name'])
        following = self.store.discover(query, limit=1, offset=1,
                                        view_id=first['retrieval']['view_id'])
        self.assertEqual(['incidental'], [c['name'] for c in following['candidates']])

    def test_instruction_only_lookup_and_exact_common_word_name_are_retained(self):
        make_catalog_skill(self.root/'skills', 'how', description='Explain systems.')
        make_catalog_skill(self.root/'skills', 'ledger-tool', description='Reconcile accounts.',
                           body='A peculiar narwhal checksum is recorded here.')
        self.prepare()
        self.assertEqual('how', self.store.discover('how')['candidates'][0]['name'])
        self.assertEqual('ledger-tool', self.store.discover('narwhal checksum')['candidates'][0]['name'])

    def test_scoped_metadata_does_not_include_an_excluded_source(self):
        make_catalog_skill(self.root/'skills', 'ledger-tool', description='Compare ledger transactions.')
        first = self.prepare()
        before = self.store.discover('compare ledger transactions', source_ids=(first.id,))
        make_catalog_skill(self.root/'excluded', 'other', description='Compare ledger transactions exactly.')
        self.prepare('excluded')
        after = self.store.discover('compare ledger transactions', source_ids=(first.id,))
        self.assertEqual(before['candidates'], after['candidates'])
        self.assertEqual(before['retrieval']['view_id'], after['retrieval']['view_id'])

    def test_legacy_order_is_available_by_user_setting(self):
        make_catalog_skill(self.root/'skills', 'ledger-tool',
                           description='Compare ledger transactions and reconcile balances.',
                           body='Unrelated implementation details. ' * 1000)
        make_catalog_skill(self.root/'skills', 'incidental', description='Render charts.',
                           body='Please compare ledger transactions and reconcile balances before closing monthly books.')
        self.prepare()
        self.config.write_text('[semantic]\nenabled=false\n[search]\nmetadata_first=false\n')
        result = self.store.discover('Please compare ledger transactions and reconcile balances before closing monthly books')
        self.assertEqual('incidental', result['candidates'][0]['name'])

    def test_cold_and_warm_preparation_return_identical_pages(self):
        make_catalog_skill(self.root/'skills', 'ledger-tool', description='Compare ledger transactions.')
        make_catalog_skill(self.root/'skills', 'body-tool', description='Render charts.', body='Compare ledger transactions.')
        self.prepare()
        query = 'compare ledger transactions'
        def pages():
            first = self.store.discover(query, limit=1)
            view = first['retrieval']['view_id']
            return [first['candidates']] + [
                self.store.discover(query, limit=1, offset=i, view_id=view)['candidates']
                for i in (1, 2)
            ]
        self.config.write_text('[semantic]\nenabled=false\n[search]\ncached_catalogs=0\n')
        cold = pages()
        self.config.write_text('[semantic]\nenabled=false\n')
        warm = pages()
        self.assertEqual(cold, warm)
        self.assertEqual(['ledger-tool', 'body-tool'], [page[0]['name'] for page in warm if page])

    def test_refresh_replaces_the_prepared_metadata_index(self):
        make_catalog_skill(self.root/'skills', 'ledger-tool', description='Compare ledger transactions.')
        make_catalog_skill(self.root/'skills', 'other-tool', description='Render charts.')
        source = self.prepare()
        self.assertEqual('ledger-tool', self.store.discover('compare ledger transactions')['candidates'][0]['name'])
        (self.root/'skills/ledger-tool/SKILL.md').write_text('---\nname: ledger-tool\ndescription: Render charts.\n---\n')
        (self.root/'skills/other-tool/SKILL.md').write_text('---\nname: other-tool\ndescription: Compare ledger transactions.\n---\n')
        scan_local_source(self.store, source.id)
        self.assertEqual('other-tool', self.store.discover('compare ledger transactions')['candidates'][0]['name'])


if __name__ == '__main__':
    unittest.main()
