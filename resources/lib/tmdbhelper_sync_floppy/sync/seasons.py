from jurialmunkey.ftools import cached_property
from tmdbhelper.lib.addon.tmdate import is_unaired_timestamp
from tmdbhelper.lib.items.database.baseview_factories.factory import BaseViewFactory
from tmdbhelper_sync_floppy.episodes import FloppyEpisodes
from tmdbhelper_sync_floppy.response import FloppyError


class FloppyTMDbSeason:
    """Released episodes of one season from TMDbHelper's locally cached TMDb data.

    Floppy's TMDb-sourced shows share TMDb's season and episode numbering, so the
    cached listing replaces a Floppy request for each season during sync.
    """

    def __init__(self, tmdb_id, season):
        self.tmdb_id = tmdb_id
        self.season = season

    @cached_property
    def episodes(self):
        return self.get_episodes()

    def get_episodes(self):
        entries = BaseViewFactory('episodes', 'tv', self.tmdb_id, season=self.season).data
        if entries is None:
            raise FloppyError(f'TMDb season tv.{self.tmdb_id}.{self.season} is unavailable')
        return entries

    @cached_property
    def aired_episodes(self):
        return self.get_aired_episodes()

    def get_aired_episodes(self):
        return [
            entry for entry in self.episodes
            if not is_unaired_timestamp(entry['infolabels'].get('premiered'))]

    @property
    def aired_count(self):
        return len(self.aired_episodes)

    def get_aired_records(self):
        return [self.get_record(entry) for entry in self.aired_episodes]

    def get_record(self, entry):
        infolabels = entry['infolabels']
        return {
            'item_type': 'episode',
            'tmdb_type': 'tv',
            'tmdb_id': self.tmdb_id,
            'season_number': self.season,
            'episode_number': int(entry['params']['episode']),
            'title': infolabels.get('title'),
            'year': infolabels.get('year'),
            'premiered': infolabels.get('premiered'),
            'runtime': infolabels.get('duration'),
        }


class FloppyTMDbEpisodes(FloppyEpisodes):
    """Floppy's visible seasons of a show, with released episodes from TMDbHelper's TMDb cache."""

    def get_records(self):
        return [
            record for season in self.seasons
            for record in FloppyTMDbSeason(
                self.tmdb_id, season['item']['season_number']).get_aired_records()]
