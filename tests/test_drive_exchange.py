import io
import json
import unittest
import unittest.mock
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.error import HTTPError

from radar.drive_exchange import DriveExchange


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.drive = DriveExchange({}, {'inbox': 'inbox', 'accepted': 'accepted', 'snapshots': 'snapshots'})
        self.drive.stale_wait = 0

    def mirror(self, **extra):
        return json.dumps(dict({'checked_at': datetime.now(timezone.utc).isoformat(),
                                'snapshot': {'items': []}, 'preferences': {}, 'files': []}, **extra)).encode()

    def http_error(self, code, reason):
        body = json.dumps({'error': {'code': code, 'errors': [{'reason': reason, 'message': 'file abc123'}]}})
        return HTTPError('https://www.googleapis.com/drive/v3/files/abc123', code, 'refused', {}, io.BytesIO(body.encode()))

    def test_refusal_reports_googles_reason_without_the_message(self):
        self.drive.token, self.drive.expires = 'token', float('inf')
        with patch('radar.drive_exchange.urlopen', side_effect=self.http_error(403, 'insufficientFilePermissions')) as opened, \
             patch('radar.drive_exchange.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, r'HTTP 403: insufficientFilePermissions\)$'):
                self.drive.read('abc123')
        self.assertEqual(opened.call_count, 1, 'a permission refusal is not retried')

    def test_throttled_download_is_retried_until_it_succeeds(self):
        self.drive.token, self.drive.expires = 'token', float('inf')
        answer = unittest.mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b'contents'
        responses = [self.http_error(403, 'userRateLimitExceeded'), self.http_error(429, 'rateLimitExceeded'), answer]
        with patch('radar.drive_exchange.urlopen', side_effect=responses), \
             patch('radar.drive_exchange.time.sleep') as slept:
            self.assertEqual(self.drive.read('abc123'), b'contents')
        self.assertEqual(slept.call_count, 2)

    def test_server_error_on_upload_is_not_repeated(self):
        self.drive.token, self.drive.expires = 'token', float('inf')
        with patch('radar.drive_exchange.urlopen', side_effect=self.http_error(503, 'backendError')) as opened, \
             patch('radar.drive_exchange.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, 'HTTP 503'):
                self.drive.request('files?uploadType=multipart', data=b'body', upload=True)
        self.assertEqual(opened.call_count, 1, 'the file may already have been committed')

    def test_stale_mirror_is_waited_for_before_failing(self):
        self.drive.folders['state'] = 'mirror'
        self.drive.stale_wait = 900
        bodies = [b'{"checked_at":"2020-01-01T00:00:00Z"}', self.mirror(capabilities=['published_precision'])]
        with patch.object(self.drive, 'read', side_effect=bodies), \
             patch.object(self.drive, 'list_files', return_value=[]), \
             patch('radar.drive_exchange.time.sleep') as slept:
            snapshot, _, _ = self.drive.state()
        self.assertEqual(snapshot, {'items': []})
        self.assertEqual(slept.call_count, 1)
        self.assertEqual(self.drive.capabilities, {'published_precision'})

    def test_quick_repeat_reads_reuse_one_download_until_an_upload(self):
        self.drive.folders['state'] = 'mirror'
        with patch.object(self.drive, 'read', return_value=self.mirror()) as read, \
             patch.object(self.drive, 'list_files', return_value=[]):
            self.drive.state()
            self.drive.state()
            self.assertEqual(read.call_count, 1)
            self.drive._cached = None  # what upload() does first
            self.drive.state()
            self.assertEqual(read.call_count, 2)

    def test_listing_reads_all_pages(self):
        responses = [b'{"files":[{"id":"one"}],"nextPageToken":"next"}', b'{"files":[{"id":"two"}]}']
        with patch.object(self.drive, 'request', side_effect=responses):
            self.assertEqual(self.drive.list_files('inbox'), [{'id': 'one'}, {'id': 'two'}])

    def test_response_lost_upload_is_reused_without_overwriting(self):
        with patch.object(self.drive, 'list_files', return_value=[{'name': 'edition.json', 'id': 'existing'}]), \
             patch.object(self.drive, 'read', return_value=b'exact bytes'), \
             patch.object(self.drive, 'request', side_effect=AssertionError('must not upload again')):
            self.assertEqual(self.drive.upload('edition.json', b'exact bytes'), 'existing')

    def test_conflicting_file_cannot_be_overwritten(self):
        with patch.object(self.drive, 'list_files', return_value=[{'name': 'edition.json', 'id': 'existing'}]), \
             patch.object(self.drive, 'read', return_value=b'changed'):
            with self.assertRaisesRegex(ValueError, 'conflicts'):
                self.drive.upload('edition.json', b'{"edition_date":"2026-09-19"}')

    def test_upload_readback_must_match_original_bytes(self):
        with patch.object(self.drive, 'list_files', return_value=[]), \
             patch.object(self.drive, 'request', return_value=b'{"id":"created"}'), \
             patch.object(self.drive, 'read', return_value=b'changed'):
            with self.assertRaisesRegex(RuntimeError, 'readback differs'):
                self.drive.upload('edition.json', b'{"edition_date":"2026-09-19"}')

    def test_state_uses_app_owned_mirror_and_preserves_new_upload_bytes(self):
        self.drive.folders['state'] = 'mirror'
        state = {'checked_at': datetime.now(timezone.utc).isoformat(),
                 'snapshot': {'items': []}, 'preferences': {'ratings': {}},
                 'files': [{'name': 'approved.json', 'raw': '{ "original": true }'}]}
        bodies = {'mirror': json.dumps(state).encode(), 'new': b'{ "new": true }'}
        with patch.object(self.drive, 'read', side_effect=lambda fid: bodies[fid]), \
             patch.object(self.drive, 'list_files', return_value=[{'id': 'new', 'name': 'new.json'}]):
            snapshot, prefs, files = self.drive.state()
        self.assertEqual(snapshot, {'items': []})
        self.assertEqual(prefs, {'ratings': {}})
        self.assertEqual(dict(files), {'approved.json': b'{ "original": true }', 'new.json': b'{ "new": true }'})

    def test_stale_state_stops_research_instead_of_using_old_exclusions(self):
        self.drive.folders['state'] = 'mirror'
        with patch.object(self.drive, 'read', return_value=b'{"checked_at":"2020-01-01T00:00:00Z"}'):
            with self.assertRaisesRegex(RuntimeError, 'mirror is stale'):
                self.drive.state()

    def test_gateway_disposed_original_cannot_resurrect_rejected_candidate(self):
        self.drive.folders['state'] = 'mirror'
        state = {'checked_at': datetime.now(timezone.utc).isoformat(),
                 'snapshot': {'items': []}, 'preferences': {}, 'files': []}
        bodies = {'mirror': json.dumps(state).encode(), 'rejected': b'{"kind":"digest"}'}
        with patch.object(self.drive, 'read', side_effect=lambda fid: bodies[fid]), \
             patch.object(self.drive, 'list_files', return_value=[{'id': 'rejected', 'name': 'rejected.json', 'trashed': True}]):
            _, _, files = self.drive.state()
        self.assertEqual(files, [])
