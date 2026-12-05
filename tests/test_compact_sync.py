"""Standalone unit tests; stub Kodi dependencies, not provider implementation."""
from functools import cached_property
from pathlib import Path
import importlib
import sys
import types
import unittest
from unittest.mock import Mock, patch


class CompactSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lib = str(Path(__file__).resolve().parents[1] / 'resources/lib')
        sys.path.insert(0, lib)
        cls.addClassCleanup(sys.path.remove, lib)
        stubs = {}
        for name, attrs in {
            'requests': {'Session': Mock, 'RequestException': RuntimeError},
            'xbmc': {'Monitor': lambda: types.SimpleNamespace(abortRequested=lambda: False)},
            'jurialmunkey.ftools': {'cached_property': cached_property},
            'jurialmunkey.parser': {'try_int': int},
            'tmdbhelper.lib.addon.logger': {'kodi_log': Mock()},
            'tmdbhelper_sync_floppy.sync.store': {'FloppySyncStore': Mock},
            'tmdbhelper_sync_floppy.sync.state': {'FloppySyncState': Mock},
            'tmdbhelper_sync_floppy.dates': {'utc_timestamp': lambda value: value},
        }.items():
            module = types.ModuleType(name)
            module.__dict__.update(attrs)
            stubs[name] = module
        # Bypass Kodi provider registration while testing real submodules.
        for name, directory in (
            ("tmdbhelper_sync_floppy", Path(lib) / "tmdbhelper_sync_floppy"),
            ("tmdbhelper_sync_floppy.sync", Path(lib) / "tmdbhelper_sync_floppy/sync"),
        ):
            package = types.ModuleType(name)
            package.__path__ = [str(directory)]
            package.__package__ = name
            stubs[name] = package

        context = patch.dict(sys.modules, stubs)
        context.start()
        cls.addClassCleanup(context.stop)
        cls.api_class = importlib.import_module('tmdbhelper_sync_floppy.api').FloppyAPI
        cls.pagination_class = importlib.import_module('tmdbhelper_sync_floppy.pagination').FloppyPagination
        snapshot = importlib.import_module('tmdbhelper_sync_floppy.sync.snapshot')
        cls.snapshot_class = snapshot.FloppySnapshot
        cls.collection_class = snapshot.FloppyCollectionSnapshot
        cls.error_class = importlib.import_module('tmdbhelper_sync_floppy.response').FloppyError

    def setUp(self):
        api = self.api_class('http://example.invalid', 'test-token', '/tmp')
        importlib.import_module('tmdbhelper_sync_floppy.snapshot_cache').compact_snapshots.invalidate(api.compact_account)

    def test_cross_instance_compact_cache(self):
        first = self.api_class('http://example.invalid', 'test-token', '/tmp')
        second = self.api_class('http://example.invalid', 'test-token', '/tmp')
        first.get_items = Mock(return_value=['shared'])
        second.get_items = Mock(return_value=['duplicate'])
        self.assertEqual(first.get_media('movie', compact=True), ['shared'])
        self.assertEqual(second.get_media('movie', compact=True), ['shared'])
        second.get_items.assert_not_called()

    def test_media_parameters(self):
        api = self.api_class('http://example.invalid', 'test-token', '/tmp')
        api.get_snapshot = Mock()
        api.get_media('movie', 3, compact=True)
        api.get_snapshot.assert_called_once_with('media/movie', {'status': 3, 'representation': 'sync'})
        api.get_snapshot.reset_mock()
        api.get_media('tv')
        api.get_snapshot.assert_called_once_with('media/tv', {})

    def test_snapshot_requests_compact(self):
        api = Mock()
        self.snapshot_class(api, 'show').get_media_entries(status=0)
        api.get_media.assert_called_once_with('tv', status=0, compact=True)
        api.get_snapshot.return_value = []
        self.assertEqual(self.collection_class(api, 'movie').get_items(), [])
        api.get_snapshot.assert_called_once_with('collection', {'representation': 'sync'})

    def test_full_and_compact_cache_keys_are_distinct(self):
        api = self.api_class('http://example.invalid', 'test-token', '/tmp')
        api.get_items = Mock(side_effect=[['full'], ['sync']])
        self.assertEqual(api.get_media('movie'), ['full'])
        self.assertEqual(api.get_media('movie', compact=True), ['sync'])
        self.assertEqual(api.get_media('movie'), ['full'])
        self.assertEqual(api.get_media('movie', compact=True), ['sync'])
        self.assertEqual(api.get_items.call_count, 2)

    @staticmethod
    def page(offset):
        return {
            'pagination': {'total': 2, 'limit': 1, 'offset': offset},
            'results': [{'id': offset, 'watch_providers': {'large': True},
                         'item': {'media_id': str(offset), 'watch_providers': {'large': True}}}],
        }

    def test_old_server_pages_pruned_only_in_sync_mode(self):
        for compact in (False, True):
            with self.subTest(compact=compact):
                api = Mock()
                api.read.side_effect = [self.page(0), self.page(1)]
                params = {'representation': 'sync'} if compact else {}
                pager = self.pagination_class(api, 'media/movie', params)
                pager.limit = 1
                items = pager.get_items()
                self.assertEqual([row['id'] for row in items], [0, 1])
                for item in items:
                    self.assertEqual('watch_providers' in item, not compact)
                    self.assertEqual('watch_providers' in item['item'], not compact)
                self.assertEqual(api.read.call_count, 2)
                self.assertEqual(api.read.call_args.kwargs['params'], dict(params, limit=1, offset=1))

    def test_compact_page_without_provider_metadata(self):
        api = Mock()
        page = self.page(0)
        page['pagination']['total'] = 1
        page['results'] = [{'id': 1, 'item': {'media_id': '42'}}]
        api.read.return_value = page
        self.assertEqual(self.pagination_class(api, 'media/movie', {'representation': 'sync'}).get_items(), page['results'])

    def test_changed_total_does_not_return_partial_snapshot(self):
        api = Mock()
        second = self.page(1)
        second['pagination']['total'] = 3
        api.read.side_effect = [self.page(0), second]
        pager = self.pagination_class(api, 'media/movie', {'representation': 'sync'})
        pager.limit = 1
        with self.assertRaises(self.error_class):
            pager.get_items()


if __name__ == '__main__':
    unittest.main()
