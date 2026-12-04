from urllib.parse import urlsplit, urlunsplit
from xbmcaddon import Addon
from xbmcvfs import translatePath
from tmdbhelper_sync_floppy.oauth import FloppyOAuthCredentials, FloppyOAuthStore, FloppyOAuthError


class FloppySettings:
    addon_id = 'script.module.tmdbhelper.sync.floppy'

    def __init__(self):
        self.addon = Addon(self.addon_id)

    @property
    def profile(self):
        return translatePath(self.addon.getAddonInfo('profile'))

    @property
    def server_url(self):
        value = self.addon.getSetting('server_url').strip().rstrip('/')
        if not value:
            return ''
        parts = urlsplit(value)
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            raise ValueError('Floppy server URL must be an HTTP or HTTPS address')
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError('Floppy server URL must not contain credentials, a query or a fragment')
        path = parts.path.rstrip('/')
        if path.endswith('/api/v1'):
            path = path[:-7]
        return urlunsplit((parts.scheme, parts.netloc, path, '', ''))

    @property
    def api_token(self):
        return self.addon.getSetting('api_token').strip()

    @property
    def use_oauth(self):
        return self.addon.getSetting('auth_method') == '1'

    @property
    def oauth_store(self):
        return FloppyOAuthStore(self.profile)

    @property
    def oauth_credentials(self):
        record = self.oauth_store.load()
        if record is None or record['server_url'] != self.server_url:
            return None
        return FloppyOAuthCredentials(self.oauth_store, self.server_url, record['grant_id'])

    @property
    def is_configured(self):
        # TMDbHelper calls is_authorized() without guarding it, so an invalid URL
        # must read as "not configured" rather than raise into its menus.
        try:
            if not self.server_url:
                return False
            if self.use_oauth:
                return self.oauth_credentials is not None
            return bool(self.api_token)
        except (ValueError, FloppyOAuthError) as exc:
            from xbmc import log, LOGWARNING
            log(f'TMDbHelper Floppy: {exc}', LOGWARNING)
            return False
