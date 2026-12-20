"""Equal fused scores should use declared purpose before alphabetical order."""
import math
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from capalith.intake import scan_local_source
from capalith.store import Store, StoreError
from tests.helpers import isolated_environment
from tests.test_catalog import make_catalog_skill


def vector(first):
    return struct.pack('<384f', first, math.sqrt(1 - first * first), *([0.0] * 382))


class MetadataTieTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / 'settings.toml'
        self.config.write_text('')
        self.config.chmod(0o600)
        environment = patch.dict(os.environ, isolated_environment({
            'HOME': str(self.root), 'CAPALITH_CONFIG': str(self.config),
        }), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        make_catalog_skill(self.root / 'skills', 'aa-chart', description='Ledger totals.')
        make_catalog_skill(self.root / 'skills', 'zz-ledger', description='Render ledger totals.')
        self.store = Store(self.root / 'catalog.sqlite3')
        self.store.initialize()
        def embeddings(texts):
            return tuple(vector(.9 if 'aa-chart' in text else .8) for text in texts)
        with patch('capalith.semantic.embed_documents', side_effect=embeddings):
            scan_local_source(self.store, self.store.add_local_source(self.root / 'skills').id)
        query = patch('capalith.store._semantic_query_vector', return_value=vector(1.0))
        query.start()
        self.addCleanup(query.stop)

    def test_equal_fused_scores_use_metadata_order_and_paging_stays_complete(self):
        first = self.store.discover('render ledger now', limit=1)
        self.assertEqual('zz-ledger', first['candidates'][0]['name'])
        second = self.store.discover('render ledger now', limit=1, offset=1,
                                     view_id=first['retrieval']['view_id'])
        self.assertEqual('aa-chart', second['candidates'][0]['name'])
        self.assertEqual(first['candidates'][0]['score']['fused_score'],
                         second['candidates'][0]['score']['fused_score'])
        self.config.write_text('[search]\nmetadata_ties=false\n')
        self.assertEqual('aa-chart', self.store.discover('render ledger now')['candidates'][0]['name'])
        with self.assertRaisesRegex(StoreError, 'stale_view'):
            self.store.discover('render ledger now', offset=1, view_id=first['retrieval']['view_id'])

    def test_metadata_cannot_overrule_a_higher_fused_score(self):
        self.config.write_text('[search.fusion_weights]\nlexical=1.0\nsemantic=2.0\n')
        self.assertEqual('aa-chart', self.store.discover('render ledger now')['candidates'][0]['name'])
