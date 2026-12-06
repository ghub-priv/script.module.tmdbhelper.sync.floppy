from itertools import chain
from jurialmunkey.ftools import cached_property
from tmdbhelper.lib.addon.tmdate import get_timestring_zulu_now
from tmdbhelper_sync_floppy.dates import utc_timestamp
from tmdbhelper_sync_floppy.media import FloppyMedia


class FloppyEpisodes:
    def __init__(self, api, tmdb_id, season=None, skip_hidden=False, *, compact=False):
        self.api = api
        self.tmdb_id = tmdb_id
        self.season = season
        self.skip_hidden = skip_hidden
        self.compact = compact

    @cached_property
    def seasons(self):
        return self.get_seasons()

    def get_entries(self, path):
        if self.compact:
            return self.api.get_items(path, {"representation": "sync"})
        return self.api.get_snapshot(path)

    def get_seasons(self):
        path = self.api.media_path('tv', self.tmdb_id)
        entries = self.get_entries(f'{path}/seasons')
        return [
            item for item in entries
            if (self.season is None and item['item']['season_number'] > 0
                or item['item']['season_number'] == self.season)
            and (not self.skip_hidden or item['status'] not in (2, 4))
        ]

    def get_episode_entries(self, season_number):
        path = self.api.media_path("tv", self.tmdb_id, season_number)
        return self.get_entries(f"{path}/episodes")

    def get_season_episodes(self, season):
        return self.get_episode_entries(season["item"]["season_number"])

    def get_released_episode_count(self, season_number):
        return len({
            record["episode_number"]
            for record in self.iter_released_records(
                self.get_episode_entries(season_number))
        })

    def get_records(self):
        return list(self.iter_records())

    def iter_records(self):
        entries = chain.from_iterable(self.get_season_episodes(season) for season in self.seasons)
        yield from self.iter_released_records(entries)

    @staticmethod
    def iter_released_records(entries):
        media = (FloppyMedia(entry) for entry in entries)
        now = get_timestring_zulu_now()
        yield from (
            item.record for item in media
            if item.is_supported and item.item.get('release_datetime')
            and utc_timestamp(item.item['release_datetime']) <= now
        )
