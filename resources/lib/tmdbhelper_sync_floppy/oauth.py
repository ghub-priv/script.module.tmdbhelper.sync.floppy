from json import dump, load
from os import fsync, makedirs, replace, unlink
from os.path import join
from tempfile import NamedTemporaryFile
from time import time
from uuid import uuid4
from requests import post, RequestException
from tmdbhelper.lib.files.sqlite_mutex import SQLiteMutex
from tmdbhelper_sync_floppy.response import FloppyError


DEVICE_GRANT = 'urn:ietf:params:oauth:grant-type:device_code'
SCOPES = (
    'watchlist:read', 'watchlist:write', 'progress:read', 'progress:write',
    'lists:read', 'lists:write', 'sync:read', 'scrobble:write',
)


class FloppyOAuthError(FloppyError):
    """OAuth error with a safe, fixed message rather than a server-supplied body."""


class FloppyOAuthStore:
    def __init__(self, profile):
        self.profile = profile
        self.path = join(profile, 'oauth.json')

    def lock(self):
        return SQLiteMutex(f'{self.path}.credentials', timeout=60)

    def load(self):
        try:
            with open(self.path, encoding='utf-8') as file:
                record = load(file)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise FloppyOAuthError('Unable to read Floppy OAuth credentials') from exc
        if not isinstance(record, dict):
            raise FloppyOAuthError('Invalid Floppy OAuth credentials')
        keys = ('server_url', 'client_id', 'grant_id', 'access_token', 'refresh_token')
        if any(not isinstance(record.get(key), str) or not record[key] for key in keys):
            raise FloppyOAuthError('Invalid Floppy OAuth credentials')
        if type(record.get('expires_at')) not in (int, float):
            raise FloppyOAuthError('Invalid Floppy OAuth credentials')
        return record

    def save(self, record):
        # A single atomic replacement keeps the rotating token pair together.
        # NamedTemporaryFile creates the file with owner-only permissions.
        temporary = None
        try:
            makedirs(self.profile, exist_ok=True)
            with NamedTemporaryFile(
                    mode='w', encoding='utf-8', dir=self.profile, delete=False) as file:
                temporary = file.name
                dump(record, file)
                file.flush()
                fsync(file.fileno())
            replace(temporary, self.path)
        except OSError as exc:
            raise FloppyOAuthError('Unable to save Floppy OAuth credentials') from exc
        finally:
            if temporary is not None:
                try:
                    unlink(temporary)
                except FileNotFoundError:
                    pass

    def clear(self):
        try:
            unlink(self.path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise FloppyOAuthError('Unable to remove Floppy OAuth credentials') from exc


class FloppyOAuthClient:
    timeout = 15
    errors = (
        'authorization_pending', 'slow_down', 'access_denied', 'expired_token',
        'invalid_grant', 'invalid_client', 'invalid_scope', 'unauthorized_client',
        'unsupported_grant_type', 'invalid_request', 'invalid_client_metadata',
    )

    def __init__(self, server_url):
        self.server_url = server_url

    def request(self, endpoint, data):
        try:
            response = post(
                f'{self.server_url}/oauth/{endpoint}', data=data,
                headers={'Accept': 'application/json'}, timeout=self.timeout,
                allow_redirects=False)
        except RequestException as exc:
            raise FloppyOAuthError('Unable to connect to Floppy OAuth', 503) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise FloppyOAuthError('Invalid Floppy OAuth response', 502)
        if response.status_code not in (200, 201):
            code = payload.get('error')
            if code not in self.errors:
                code = None
            raise FloppyOAuthError(
                f'Floppy OAuth request failed (HTTP {response.status_code})',
                response.status_code, code=code)
        return payload

    @staticmethod
    def require_string(payload, key):
        value = payload.get(key)
        if not isinstance(value, str) or not value or not value.isprintable():
            raise FloppyOAuthError(f'Invalid Floppy OAuth {key}')
        return value

    @staticmethod
    def require_seconds(payload, key):
        value = payload.get(key)
        if type(value) is not int or value <= 0:
            raise FloppyOAuthError(f'Invalid Floppy OAuth {key}')
        return value

    def register(self):
        payload = self.request('register', {'client_name': 'TMDbHelper Sync - Floppy'})
        return self.require_string(payload, 'client_id')

    def authorize(self, client_id):
        return self.request('device/authorization', {
            'client_id': client_id, 'scope': ' '.join(SCOPES),
        })

    def exchange(self, client_id, grant_type, **parameters):
        started = time()
        payload = self.request('token', dict(
            parameters, client_id=client_id, grant_type=grant_type))
        if self.require_string(payload, 'token_type').lower() != 'bearer':
            raise FloppyOAuthError('Unsupported Floppy OAuth token type')
        if set(self.require_string(payload, 'scope').split()) != set(SCOPES):
            raise FloppyOAuthError('Unexpected Floppy OAuth token permissions')
        return {
            'access_token': self.require_string(payload, 'access_token'),
            'refresh_token': self.require_string(payload, 'refresh_token'),
            'expires_at': started + self.require_seconds(payload, 'expires_in'),
            'refresh_pending': False,
        }

    def revoke(self, record):
        self.request('revoke', {
            'client_id': record['client_id'], 'token': record['refresh_token'],
        })


class FloppyOAuthCredentials:
    """One local grant identity survives access/refresh token rotation."""
    refresh_margin = 60

    def __init__(self, store, server_url, grant_id):
        self.store = store
        self.server_url = server_url
        self.grant_id = grant_id
        self.client = FloppyOAuthClient(server_url)

    @property
    def identity(self):
        return f'oauth:{self.grant_id}'

    def get_record(self):
        record = self.store.load()
        if (
                record is None or record['server_url'] != self.server_url
                or record['grant_id'] != self.grant_id):
            raise FloppyOAuthError('Floppy OAuth authorisation has changed', 401)
        return record

    def get_access_token(self, rejected=None):
        record = self.get_record()
        if self.is_usable(record, rejected):
            return record['access_token']
        with self.store.lock() as lock:
            if lock.lockstate == -1:
                raise FloppyOAuthError('Unable to lock Floppy OAuth credentials', 503)
            # Another Kodi interpreter may have refreshed while we waited.
            record = self.get_record()
            if record.get('refresh_pending'):
                raise FloppyOAuthError('Floppy OAuth refresh was interrupted; disconnect and authorise again', 401)
            if self.is_usable(record, rejected):
                return record['access_token']
            # A lost response can leave the old refresh token already consumed.
            # Never automatically replay an exchange whose result is uncertain.
            self.store.save(dict(record, refresh_pending=True))
            tokens = self.client.exchange(
                record['client_id'], 'refresh_token', refresh_token=record['refresh_token'])
            self.store.save(dict(record, **tokens))
            return tokens['access_token']

    def is_usable(self, record, rejected):
        return (
            not record.get('refresh_pending')
            and record['expires_at'] > time() + self.refresh_margin
            and record['access_token'] != rejected)

    @staticmethod
    def new_record(server_url, client_id, tokens):
        return dict(tokens, server_url=server_url, client_id=client_id, grant_id=uuid4().hex)
