"""Pipeline completion diagnostics without Solr, Scrapy or database services."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import MagicMock, patch


class PipelineStatusTests(unittest.TestCase):
    def setUp(self):
        names = ['pysolr', 'scrapy', 'scrapy.utils', 'scrapy.utils.log',
                 'scrapy.utils.project', 'scrapy.exceptions', 'common', 'common.utils']
        mocks = {name: MagicMock() for name in names}
        mocks['scrapy.exceptions'].DropItem = type('DropItem', (Exception,), {})
        source = Path(__file__).resolve().parents[2] / 'src/indexing/indexer/pipelines.py'
        spec = importlib.util.spec_from_file_location('pipeline_under_test', source)
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, mocks):
            spec.loader.exec_module(self.module)
        self.stats = MagicMock()
        self.values = {}
        self.stats.get_value.side_effect = self.values.get
        spider = SimpleNamespace(domain='example.invalid', start_urls=['https://example.invalid'],
                                 site_config={'full_index': False, 'tier': 1})
        self.pipeline = self.module.SolrPipeline(self.stats, 'unused', SimpleNamespace(spider=spider))
        self.pipeline.solr = MagicMock()

    def message(self):
        return self.module.update_indexing_status.call_args.args[3]

    def test_empty_incremental_index_reports_zero_and_index_type(self):
        self.pipeline.close_spider()
        self.assertIn('SUCCESS: 0 documents found.', self.message())
        self.assertIn('Incremental index', self.message())
        self.assertNotIn('None', self.message())
        self.pipeline.solr.delete.assert_not_called()
        self.module.deactivate_indexing.assert_not_called()

    def test_incremental_counts_buffered_documents_and_retains_log_counts(self):
        self.pipeline.items = [{}]
        self.values.update({'item_scraped_count': 1, 'log_count/WARNING': 10, 'log_count/ERROR': 20})
        self.pipeline.close_spider()
        self.assertIn('SUCCESS: 1 documents found.', self.message())
        self.assertIn('Incremental index', self.message())
        self.assertIn('log_count/WARNING: 10', self.message())
        self.assertIn('log_count/ERROR: 20', self.message())

    def test_empty_full_index_remains_a_warning(self):
        self.pipeline.crawler.spider.site_config['full_index'] = True
        self.module.get_last_complete_indexing_log_message.return_value = ''
        self.pipeline.close_spider()
        self.assertTrue(self.message().startswith('WARNING: No documents found.'))
        self.pipeline.solr.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
