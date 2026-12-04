from time import monotonic
from urllib.parse import urlsplit
from xbmc import Monitor
from xbmcgui import Dialog, DialogProgress
from tmdbhelper_sync_floppy.oauth import (
    DEVICE_GRANT, FloppyOAuthClient, FloppyOAuthCredentials, FloppyOAuthError,
)
from tmdbhelper_sync_floppy.settings import FloppySettings


class FloppyOAuthDialog:
    def __init__(self):
        self.settings = FloppySettings()
        self.store = self.settings.oauth_store
        self.dialog = Dialog()
        self.heading = 'Floppy'

    def text(self, string_id):
        return self.settings.addon.getLocalizedString(string_id)

    def run(self, action):
        try:
            if action == 'oauth_authorize':
                self.authorize()
            elif action == 'oauth_disconnect':
                self.disconnect()
        except (FloppyOAuthError, ValueError) as exc:
            self.dialog.ok(self.heading, str(exc))

    def authorize(self):
        server_url = self.settings.server_url
        if not server_url:
            raise FloppyOAuthError(self.text(32009))
        if self.store.load() is not None:
            raise FloppyOAuthError(self.text(32023))
        if urlsplit(server_url).scheme == 'http' and not self.dialog.yesno(
                self.heading, self.text(32024)):
            return
        client = FloppyOAuthClient(server_url)
        client_id = client.register()
        device = client.authorize(client_id)
        tokens = self.poll(client, client_id, device)
        if tokens is None:
            return
        record = FloppyOAuthCredentials.new_record(server_url, client_id, tokens)
        try:
            with self.store.lock() as lock:
                if lock.lockstate == -1 or self.store.load() is not None:
                    raise FloppyOAuthError(self.text(32023))
                if self.settings.server_url != server_url:
                    raise FloppyOAuthError(self.text(32025))
                self.store.save(record)
        except (FloppyOAuthError, ValueError):
            # Do not leave a second authorised grant behind on a local conflict.
            try:
                client.revoke(record)
            except FloppyOAuthError:
                pass
            raise
        self.settings.addon.setSetting('auth_method', '1')
        self.dialog.ok(self.heading, self.text(32026))

    def poll(self, client, client_id, device):
        code = client.require_string(device, 'user_code')
        device_code = client.require_string(device, 'device_code')
        uri = client.require_string(device, 'verification_uri')
        if uri != f'{client.server_url}/oauth/device':
            raise FloppyOAuthError(self.text(32027))
        lifetime = client.require_seconds(device, 'expires_in')
        interval = client.require_seconds(device, 'interval') if 'interval' in device else 5
        deadline = monotonic() + lifetime
        message = self.text(32028).format(uri, code)
        progress = DialogProgress()
        monitor = Monitor()
        progress.create(self.heading, message)
        try:
            next_poll = monotonic() + interval
            while not progress.iscanceled() and not monitor.abortRequested():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise FloppyOAuthError(self.text(32029))
                progress.update(min(99, int(100 * (1 - remaining / lifetime))), message)
                wait = next_poll - monotonic()
                if wait > 0:
                    monitor.waitForAbort(min(0.25, wait, remaining))
                    continue
                try:
                    return client.exchange(client_id, DEVICE_GRANT, device_code=device_code)
                except FloppyOAuthError as exc:
                    if exc.code == 'slow_down':
                        interval += 5
                    elif exc.code == 'authorization_pending':
                        pass
                    elif exc.code == 'access_denied':
                        raise FloppyOAuthError(self.text(32030)) from exc
                    elif exc.code == 'expired_token':
                        raise FloppyOAuthError(self.text(32029)) from exc
                    else:
                        raise
                next_poll = monotonic() + interval
        finally:
            progress.close()
        return None

    def disconnect(self):
        with self.store.lock() as lock:
            if lock.lockstate == -1:
                raise FloppyOAuthError(self.text(32031))
            record = self.store.load()
            if record is None:
                return
            if not self.dialog.yesno(self.heading, self.text(32032)):
                return
            try:
                FloppyOAuthClient(record['server_url']).revoke(record)
            except FloppyOAuthError:
                if not self.dialog.yesno(self.heading, self.text(32033)):
                    return
            self.store.clear()
        self.dialog.ok(self.heading, self.text(32034))
