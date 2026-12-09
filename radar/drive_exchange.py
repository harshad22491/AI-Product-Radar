"""Narrow Drive file exchange. OAuth secrets are supplied only to this process."""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

# Google reports short-term throttling as HTTP 403 with one of these reasons.
RATE_LIMIT_REASONS = frozenset({'userRateLimitExceeded', 'rateLimitExceeded'})
TRANSIENT_STATUS = (429, 500, 502, 503, 504)
ATTEMPTS = 5


def error_reason(error):
    """Google's machine-readable reason for a failed request, or ''."""
    try:
        detail = json.loads(error.read().decode('utf-8', 'replace')).get('error', {})
        first = (detail.get('errors') or [{}])[0]
        reason = first.get('reason') or detail.get('status') or ''
    except Exception:
        return ''
    # A reason is an identifier; anything else in the body may name files.
    return re.sub(r'[^A-Za-z0-9_.-]', '', str(reason))[:80]


class StaleState(RuntimeError):
    """The dispatcher has not refreshed the mirror; retrying at once cannot help."""


class DriveExchange:
    # A dispatcher tick that overlaps the previous one skips a mirror refresh.
    stale_wait = 15 * 60
    stale_poll = 60
    # Attempts that fail within seconds reuse one download instead of bursting.
    cache_seconds = 90

    def __init__(self, credentials, folders):
        self.credentials = credentials
        self.folders = folders
        self.token = None
        self.expires = 0
        self.capabilities = frozenset()
        self._cached = None

    @classmethod
    def from_env(cls):
        return cls(json.loads(os.environ['GOOGLE_DRIVE_OAUTH']), json.loads(os.environ['RADAR_FOLDERS']))

    def _authorize(self):
        if self.token and time.time() < self.expires:
            return
        body = {key: self.credentials[key] for key in ('client_id', 'client_secret', 'refresh_token')}
        body['grant_type'] = 'refresh_token'
        request = Request('https://oauth2.googleapis.com/token', data=urlencode(body).encode())
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
        except (HTTPError, URLError) as error:
            raise RuntimeError('Google OAuth refresh failed; verify GOOGLE_DRIVE_OAUTH') from None
        self.token = result['access_token']
        self.expires = time.time() + int(result.get('expires_in', 3600)) - 60

    def request(self, path, *, data=None, content_type=None, upload=False):
        self._authorize()
        base = 'https://www.googleapis.com/' + ('upload/' if upload else '') + 'drive/v3/'
        headers = {'Authorization': 'Bearer ' + self.token}
        if content_type:
            headers['Content-Type'] = content_type
        for attempt in range(ATTEMPTS):
            last = attempt == ATTEMPTS - 1
            try:
                with urlopen(Request(base + path, data=data, headers=headers), timeout=60) as response:
                    return response.read()
            except HTTPError as error:
                reason = error_reason(error)
                throttled = error.code == 429 or (error.code == 403 and reason in RATE_LIMIT_REASONS)
                # A throttling response is a definite refusal, so a write may be
                # repeated. A 5xx or lost connection may have committed the file.
                retry = throttled or (data is None and error.code in TRANSIENT_STATUS)
                if retry and not last:
                    time.sleep(2 ** (attempt + 1))
                    continue
                detail = f'HTTP {error.code}' + (f': {reason}' if reason else '')
                raise RuntimeError(f'Drive request failed ({detail})') from None
            except URLError:
                if data is None and not last:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise RuntimeError('Drive request failed (network error)') from None

    def list_files(self, folder=None, *, query=None):
        files, page = [], None
        while True:
            params = {'q': query or f"'{folder}' in parents and trashed = false", 'fields': 'files(id,name,trashed),nextPageToken', 'pageSize': 100}
            if page:
                params['pageToken'] = page
            result = json.loads(self.request('files?' + urlencode(params)))
            files.extend(result.get('files', []))
            page = result.get('nextPageToken')
            if not page:
                return files

    def read(self, file_id):
        return self.request('files/' + file_id + '?alt=media')

    @staticmethod
    def _age(state):
        checked = datetime.fromisoformat(state['checked_at'].replace('Z', '+00:00'))
        if checked.tzinfo is None:
            return None
        return datetime.now(timezone.utc) - checked

    @classmethod
    def _fresh(cls, state):
        age = cls._age(state)
        return age is not None and timedelta(minutes=-5) <= age <= timedelta(minutes=20)

    def _records(self, state):
        """The mirror's accepted files plus today's pending uploads."""
        records = {entry['name']: entry['raw'].encode('utf-8') for entry in state.get('files', [])}
        day = datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()
        # Only pending originals: a trashed upload might have been rejected.
        # Accepted bytes are supplied by Google's authoritative mirror instead.
        for entry in self.list_files(query=f"trashed = false and appProperties has {{ key='radar_edition' and value='{day}' }}"):
            if not entry.get('trashed'):
                records[entry['name']] = self.read(entry['id'])
        return records

    def state(self):
        cached = self._cached
        if cached and time.monotonic() - cached[0] < self.cache_seconds and self._fresh(cached[1]):
            state, records = cached[1], cached[2]
        else:
            deadline = time.monotonic() + self.stale_wait
            while True:
                state = json.loads(self.read(self.folders['state']))
                if self._fresh(state):
                    break
                if time.monotonic() >= deadline:
                    age = self._age(state)
                    minutes = 'an unknown time' if age is None else f'{int(age.total_seconds() // 60)} minutes'
                    raise StaleState('Google state mirror is stale; check the delivery dispatcher '
                                     f'(last refreshed {minutes} ago)')
                print('Google state mirror is stale; waiting for the next dispatcher refresh', flush=True)
                time.sleep(self.stale_poll)
            records = self._records(state)
            self._cached = (time.monotonic(), state, records)
        self.capabilities = frozenset(value for value in state.get('capabilities', []) if isinstance(value, str))
        return state['snapshot'], state['preferences'], list(records.items())

    def upload(self, name, raw):
        self._cached = None
        # Recover a response-lost upload by checking immutable contents.
        escaped = name.replace('\\', '\\\\').replace("'", "\\'")
        query = f"name = '{escaped}' and appProperties has {{ key='radar_exchange' and value='v1' }}"
        for entry in self.list_files(query=query):
            if self.read(entry['id']) != raw:
                raise ValueError('Immutable Drive file conflicts: ' + name)
            return entry['id']
        boundary = 'radar_' + uuid4().hex
        value = json.loads(raw)
        day = value.get('edition_date') or datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()
        metadata = json.dumps({'name': name, 'parents': [self.folders['inbox']], 'mimeType': 'application/json',
                               'appProperties': {'radar_edition': day, 'radar_exchange': 'v1'}}).encode()
        body = (f'--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n'.encode() + metadata
                + f'\r\n--{boundary}\r\nContent-Type: application/json\r\n\r\n'.encode() + raw
                + f'\r\n--{boundary}--\r\n'.encode())
        result = json.loads(self.request('files?uploadType=multipart&fields=id', data=body,
                                         content_type='multipart/related; boundary=' + boundary, upload=True))
        if self.read(result['id']) != raw:
            raise RuntimeError('Drive upload readback differs from approved bytes')
        return result['id']
