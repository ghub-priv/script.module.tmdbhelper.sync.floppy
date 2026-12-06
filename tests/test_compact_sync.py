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
            'tmdbhelper.lib.items.directories.mapper_basic': {'ItemMapper': object},
            'tmdbhelper.lib.sync.providers.monitor_lists': {'MonitorListsSupplier': object},
            "tmdbhelper.lib.addon.tmdate": {
                "get_timestring_zulu_now": lambda: "2026-01-01T00:00:00Z",
                "is_unaired_timestamp": lambda value: not value or value > "2026-01-01",
            },
            "tmdbhelper.lib.items.database.baseview_factories.factory": {
                "BaseViewFactory": Mock(),
            },
            'tmdbhelper_sync_floppy.sync.store': {'FloppySyncStore': Mock},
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
        cls.watched_class = snapshot.FloppyWatchedSnapshot
        cls.all_next_class = snapshot.FloppyAllNextEpisodesSnapshot
        cls.episodes_class = importlib.import_module('tmdbhelper_sync_floppy.episodes').FloppyEpisodes
        cls.media_class = snapshot.FloppyMedia
        cls.state_class = snapshot.FloppySyncState
        cls.seasons_module = importlib.import_module("tmdbhelper_sync_floppy.sync.seasons")
        cls.state_module = importlib.import_module("tmdbhelper_sync_floppy.sync.state")
        cls.monitor_class = importlib.import_module('tmdbhelper_sync_floppy.monitor_lists').FloppyMonitorLists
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


    def test_shared_checkpoint(self):
        first = self.api_class('http://example.invalid', 'test-token', '/tmp')
        second = self.api_class('http://example.invalid', 'test-token', '/tmp')
        other = self.api_class('http://example.invalid', 'other-token', '/tmp')
        checkpoint = {'items': {'watched': {}, 'progress': {}}}
        load = Mock(return_value=checkpoint)
        duplicate = Mock(return_value={})
        self.assertIs(first.get_sync_checkpoint(load), checkpoint)
        self.assertIs(second.get_sync_checkpoint(duplicate), checkpoint)
        load.assert_called_once_with()
        duplicate.assert_not_called()
        self.assertEqual(other.get_sync_checkpoint(lambda: {'other': True}), {'other': True})

        # Exercise the existing successful-write invalidation path.
        first.session = Mock()
        first.session.request.return_value = Mock(
            status_code=200, content=b'{}', json=Mock(return_value={}))
        first.request('media/movie', method='POST', data={})
        self.assertEqual(second.get_sync_checkpoint(duplicate), {})
        duplicate.assert_called_once_with()
        self.assertEqual(other.get_sync_checkpoint(lambda: {}), {'other': True})

    def test_state_reuses_checkpoint_for_items_and_activity(self):
        first = self.api_class("http://example.invalid", "test-token", "/tmp")
        second = self.api_class("http://example.invalid", "test-token", "/tmp")
        row = self.episode_row(1)
        checkpoint = {
            "schema": 2,
            "items": {"watched": {"1": row}, "progress": {}},
            "changed_at": {
                "watched": {"movie": "2020-01-01", "episode": "2020-01-02"},
                "progress": {"movie": "2020-01-03", "episode": "2020-01-04"},
            },
        }
        with patch.object(self.state_class, "get_checkpoint", return_value=checkpoint) as load:
            self.assertEqual(self.state_class(first).get_items("watched"), [row])
            self.assertEqual(self.state_class(second).get_last_changed("watched", "movie"), "2020-01-01")
            self.assertEqual(self.state_class(second).get_last_changed("watched", "episode"), "2020-01-02")
            self.assertEqual(self.state_class(second).get_items("progress"), [])
            load.assert_called_once_with()

    def test_old_checkpoint_schema_is_rebuilt(self):
        state = self.state_class(Mock())
        current = {"schema": 2}
        with patch.object(state, "get_initial_checkpoint", return_value=current) as bootstrap:
            for previous in (None, {}, {"schema": 1}):
                self.assertEqual(state.get_current_checkpoint(previous), (current, True))
            self.assertEqual(bootstrap.call_count, 3)

    def test_episode_changes_and_deletes_preserve_movie_activity(self):
        api = Mock()
        checkpoint = {
            "items": {"watched": {}},
            "changed_at": {
                "watched": {"movie": "2020-01-01", "episode": "2020-01-02"},
            },
            "cursors": {"watched": 1},
            "feeds": {"watched": "/changes"},
            "context": "test-context",
            "generation": "test-generation",
        }
        resource = self.state_module.FloppyWatchedResourceState(api, checkpoint)
        row = dict(self.episode_row(1), item_id=1, watched=True)

        def page(rows, cursor):
            return {
                "complete": True,
                "generation": "test-generation",
                "results": rows,
                "next_cursor": cursor,
                "has_more": False,
            }

        api.read_url.side_effect = [
            page([row], 2),
            page([{"item_id": 1, "kind": "delete"}], 3),
        ]

        self.assertTrue(resource.replay_changes())
        self.assertEqual(resource.changed_at["movie"], "2020-01-01")
        self.assertEqual(resource.changed_at["episode"], "2026-01-01T00:00:00Z")
        self.assertEqual(resource.states["1"], row)
        self.assertEqual(resource.cursor, 2)

        resource.changed_at["episode"] = "2020-01-02"

        self.assertTrue(resource.replay_changes())
        self.assertEqual(resource.changed_at["movie"], "2020-01-01")
        self.assertEqual(resource.changed_at["episode"], "2026-01-01T00:00:00Z")
        self.assertEqual(resource.states, {})
        self.assertEqual(resource.cursor, 3)

    @staticmethod
    def tmdb_episode(number, premiered="2020-01-01"):
        return {
            "params": {"episode": str(number)},
            "infolabels": {
                "title": "Episode",
                "year": 2020,
                "premiered": premiered,
                "duration": 2520,
            },
        }

    def test_season_count_uses_cached_tmdb_metadata(self):
        entries = [
            self.tmdb_episode(1),
            self.tmdb_episode(2),
            self.tmdb_episode(3, "2099-01-01"),
        ]
        with patch.object(self.seasons_module, "BaseViewFactory") as factory:
            factory.return_value.data = entries
            season = self.seasons_module.FloppyTMDbSeason(42, 2)
            self.assertEqual(season.aired_count, 2)
            self.assertEqual(len(season.get_aired_records()), 2)
            factory.assert_called_once_with("episodes", "tv", 42, season=2)

    def test_season_completion_uses_released_episode_count(self):
        api = Mock()
        snapshot = self.watched_class(api, "show")
        records = [
            {"plays": 1, "last_watched_at": "2020-01-01"},
            {"plays": 2, "last_watched_at": "2020-01-02"},
        ]
        with patch.object(self.seasons_module, "BaseViewFactory") as factory:
            factory.return_value.data = [
                self.tmdb_episode(1),
                self.tmdb_episode(2),
                self.tmdb_episode(3, "2099-01-01"),
            ]
            incomplete = snapshot.get_parent((42, 1), records[:1], "season")
            complete = snapshot.get_parent((42, 1), records, "season")
            self.assertEqual(incomplete["plays"], 0)
            self.assertEqual(complete["plays"], 1)
            self.assertEqual(complete["watched_episodes"], 2)
        self.assertEqual(api.mock_calls, [])

    @staticmethod
    def episode_row(number, season=1, released='2020-01-01T00:00:00Z'):
        return {'item': {
            'media_id': '42', 'source': 'tmdb', 'media_type': 'episode',
            'season_number': season, 'episode_number': number,
            'title': 'Episode', 'release_datetime': released, 'runtime_minutes': 42,
        }}

    @staticmethod
    def season_row(number, status=None):
        return {'item': {'season_number': number}, 'status': status}

    def test_compact_episode_stream_preserves_filtering(self):
        api = self.api_class('http://example.invalid', 'test-token', '/tmp')
        seasons = [self.season_row(0), self.season_row(1), self.season_row(2, 2),
                   self.season_row(3, 4), self.season_row(4)]
        episodes = [self.episode_row(1), self.episode_row(2, released=None),
                    self.episode_row(3, released='2099-01-01T00:00:00Z')]
        api.get_items = Mock(side_effect=[seasons, episodes, [self.episode_row(1, season=4)]])
        api.get_snapshot = Mock()
        result = list(self.episodes_class(api, 42, skip_hidden=True, compact=True).iter_records())
        self.assertEqual([(r['season_number'], r['episode_number']) for r in result], [(1, 1), (4, 1)])
        self.assertEqual(result[0]['runtime'], 2520)
        self.assertEqual(api.get_items.call_args_list, [
            unittest.mock.call('media/tv/tmdb/42/seasons', {'representation': 'sync'}),
            unittest.mock.call('media/tv/tmdb/42/1/episodes', {'representation': 'sync'}),
            unittest.mock.call('media/tv/tmdb/42/4/episodes', {'representation': 'sync'}),
        ])
        api.get_snapshot.assert_not_called()

    def test_account_episode_retrieval_remains_full(self):
        api = self.api_class('http://example.invalid', 'test-token', '/tmp')
        api.get_snapshot = Mock(side_effect=[[self.season_row(0)], [self.episode_row(1, season=0)]])
        api.get_items = Mock()
        result = self.episodes_class(api, 42, season=0).get_records()
        self.assertIsInstance(result, list)
        self.assertEqual(result[0]['season_number'], 0)
        api.get_items.assert_not_called()

    def test_watched_keys_do_not_build_records(self):
        snapshot = self.watched_class(Mock(), 'show')
        snapshot.get_states = Mock(return_value=[
            dict(self.episode_row(1), watched=True),
            dict(self.episode_row(2), watched=False),
        ])
        with patch.object(self.media_class, 'get_record', side_effect=AssertionError('unneeded record')):
            self.assertEqual(snapshot.get_watched_episode_keys(), {(42, 1, 1)})
            self.assertEqual(snapshot.get_watched_episode_keys(999), set())

    def test_all_next_episodes_excludes_canonical_watched_keys(self):
        api = self.api_class("http://example.invalid", "test-token", "/tmp")
        api.get_media = Mock(return_value=[{
            "item": {"source": "tmdb", "media_id": "42", "media_type": "tv"},
            "status": 1,
            "next_episode": {"season_number": 1, "episode_number": 2},
        }])
        api.get_items = Mock(return_value=[
            self.season_row(0),
            self.season_row(1),
            self.season_row(2, 2),
            self.season_row(3, 4),
        ])
        api.get_snapshot = Mock()

        with (
            patch.object(self.watched_class, "get_states", return_value=[
                dict(self.episode_row(1), watched=True),
            ]),
            patch.object(self.seasons_module, "BaseViewFactory") as factory,
        ):
            factory.return_value.data = [
                self.tmdb_episode(1),
                self.tmdb_episode(2),
                self.tmdb_episode(3, "2099-01-01"),
            ]
            result = self.all_next_class(api, "show").get_items()
            factory.assert_called_once_with("episodes", "tv", 42, season=1)

        self.assertEqual([row["upnext_episode_id"] for row in result], ["tv.42.1.2"])
        api.get_items.assert_called_once_with(
            "media/tv/tmdb/42/seasons", {"representation": "sync"})
        api.get_snapshot.assert_not_called()

    def test_monitored_watchlist_reuses_compact_snapshot(self):
        first = self.api_class('http://example.invalid', 'test-token', '/tmp')
        second = self.api_class('http://example.invalid', 'test-token', '/tmp')
        rows = [{'item': {'media_type': 'movie', 'source': 'tmdb', 'media_id': '42',
                          'title': 'Movie', 'ids': {'imdb': 'tt42'}}}]
        first.get_items = Mock(return_value=rows)
        second.get_items = Mock()
        self.assertEqual(first.get_media('movie', status=0, compact=True), rows)
        monitor = types.SimpleNamespace(provider=types.SimpleNamespace(
            api=second, is_authorized=lambda: True))
        expected = [{'type': 'movie', 'movie': {
            'title': 'Movie', 'ids': {'tmdb': 42, 'imdb': 'tt42'}}}]
        self.assertEqual(self.monitor_class.get_list_items(monitor, 'watchlist/movie'), expected)
        second.get_items.assert_not_called()
        second.get_list_items = Mock(return_value=rows)
        self.assertEqual(self.monitor_class.get_list_items(monitor, '123'), expected)
        second.get_list_items.assert_called_once_with('123')


if __name__ == '__main__':
    unittest.main()
