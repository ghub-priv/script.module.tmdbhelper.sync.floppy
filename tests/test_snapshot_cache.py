"""Standalone tests of the actual single-flight cache."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
import importlib.util
import unittest

spec = importlib.util.spec_from_file_location(
    'snapshot_cache_under_test',
    Path(__file__).resolve().parents[1] / 'resources/lib/tmdbhelper_sync_floppy/snapshot_cache.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CacheTests(unittest.TestCase):
    def test_concurrent_requests(self):
        cache = module.CompactSnapshots()
        started, release = Event(), Event()
        def load():
            started.set()
            if not release.wait(5):
                raise RuntimeError('test timeout')
            return ['result']
        getter = Mock(side_effect=load)
        with ThreadPoolExecutor(4) as pool:
            leader = pool.submit(cache.get, 'account', 'key', getter)
            try:
                self.assertTrue(started.wait(5))
                followers = [pool.submit(cache.get, 'account', 'key', getter) for _ in range(3)]
            finally:
                release.set()
            for future in [leader] + followers:
                self.assertEqual(future.result(5), ['result'])
        getter.assert_called_once_with()

    def test_failure_retries(self):
        cache = module.CompactSnapshots()
        getter = Mock(side_effect=[ValueError('failed'), ['ok']])
        with self.assertRaises(ValueError):
            cache.get('a', 'k', getter)
        self.assertEqual(cache.get('a', 'k', getter), ['ok'])

    def test_isolation_expiry_and_capacity(self):
        cache = module.CompactSnapshots()
        cache.capacity = 2
        with patch.object(module, 'monotonic', return_value=1):
            self.assertEqual(cache.get('a', 'k', lambda: 1), 1)
            self.assertEqual(cache.get('b', 'k', lambda: 2), 2)
            self.assertEqual(cache.get('a', 'other', lambda: 3), 3)
            self.assertEqual(len(cache.entries), 2)
            self.assertEqual(cache.get('a', 'k', lambda: 4), 4)
        with patch.object(module, 'monotonic', return_value=31):
            self.assertEqual(cache.get('a', 'k', lambda: 5), 5)

    def test_write_during_retrieval(self):
        cache = module.CompactSnapshots()
        started, release = Event(), Event()
        def load():
            started.set()
            if not release.wait(5):
                raise RuntimeError('test timeout')
            return 'old'
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(cache.get, 'a', 'k', load)
            try:
                self.assertTrue(started.wait(5))
                cache.invalidate('a')
                self.assertEqual(cache.get('a', 'k', lambda: 'new'), 'new')
            finally:
                release.set()
            self.assertEqual(old.result(5), 'old')
        self.assertEqual(cache.get('a', 'k', lambda: 'wrong'), 'new')

    def test_invalidate_only_matching_account(self):
        cache = module.CompactSnapshots()
        cache.get('a', 'k', lambda: 1)
        cache.get('b', 'k', lambda: 2)
        cache.invalidate('a')
        self.assertEqual(cache.get('a', 'k', lambda: 3), 3)
        self.assertEqual(cache.get('b', 'k', lambda: 4), 2)
