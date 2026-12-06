from uuid import uuid4
from tmdbhelper.lib.addon.logger import kodi_log
from tmdbhelper_sync_floppy.account.item import FloppyItemRequest
from tmdbhelper_sync_floppy.response import FloppyError


class FloppyWatchedRequest(FloppyItemRequest):
    def filter_targets(self, targets, remove):
        # Marking a show or season watched should not add a second play to
        # episodes that are already watched.
        if remove or self.tmdb_type == 'movie' or self.episode is not None:
            return targets
        from tmdbhelper_sync_floppy.sync.snapshot import FloppyWatchedSnapshot
        try:
            watched = FloppyWatchedSnapshot(self.api, 'show').get_watched_episode_keys(self.tmdb_id)
        except FloppyError as exc:
            # Watched state can be unavailable (e.g. while Floppy initialises sync).
            # Fall back to recording every target rather than blocking the action.
            kodi_log(f'Floppy watched state unavailable, recording all episodes: {exc}', 1)
            return targets
        return [
            (season, episode) for season, episode in targets
            if (self.tmdb_id, season, episode) not in watched]

    def send(self, remove, season, episode):
        if remove:
            return self.send_unwatch(season, episode)
        return self.send_watch(season, episode)

    def get_unwatch_payload(self, season, episode):
        payload = {
            'action': 'unwatch',
            'media_type': 'movie' if self.tmdb_type == 'movie' else 'episode',
            'ids': {'tmdb': str(self.tmdb_id)},
            'client_event_id': f'tmdbhelper:{uuid4()}',
        }
        if self.tmdb_type != 'movie':
            payload.update(season_number=season, episode_number=episode)
        return payload

    def send_unwatch(self, season, episode):
        # Floppy's watched-state endpoint cannot address episodes and only
        # changes its sync ledger. Scrobble "unwatch" retracts the recorded play.
        return self.api.request(
            'scrobble', method='POST', data=self.get_unwatch_payload(season, episode))

    def send_watch(self, season, episode):
        path = self.api.media_path(self.tmdb_type, self.tmdb_id)
        if episode is not None:
            path = f'{path}/{season}/episodes/{episode}'
        return self.api.request(
            f'{path}/watch', method='POST', data={'external_id': f'tmdbhelper:{uuid4()}'})
