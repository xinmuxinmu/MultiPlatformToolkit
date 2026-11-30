"""Offline model-status diagnostics never fetch or prepare audio."""
import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.douyin_fans import qishui, qishui_listening_media as media


TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 30, 12, tzinfo=TZ).timestamp()
OBSERVED = NOW - 86400
ARTIST, TRACK = '11111111111111111111', '33333333333333333333'
TOKEN = 'synthetic-status-private-token'
KEY = '0123456789abcdef0123456789abcdef'
URL = 'https://sample.douyinvod.com/audio?signature=synthetic-private-signature'
FIELDS = {'status', 'checked_at', 'valid_full_track_count', 'valid_preview_track_count',
          'expired_track_count', 'latest_expiry_at'}


def encoded_key():
    target = b'0' + KEY.encode('ascii')
    inner = bytearray()
    for index, value in enumerate(target):
        prior = (b'\xfa\x55' + inner)[index]
        inner.append((value + index.bit_count() + 21) ^ prior)
    return base64.b64encode(bytes((48 ^ inner[0] ^ inner[1],)) + inner).decode('ascii')


def track(identifier=TRACK, *, expiry=NOW + 60, preview=False, artist=ARTIST):
    model = {'url_expire': expiry, 'video_duration': 5.0, 'video_list': [
        {'main_url': URL, 'encrypt_info': {'spade_a': encoded_key()}}]}
    return {'id': identifier, 'duration': 5000, 'artists': [{'id': artist}],
            'label_info': {}, 'preview': {}, 'audition_info': {},
            'player_info': {'video_model_type': 2 if preview else 1,
                            'expire_at': expiry, 'video_model': json.dumps(model)}}


def capture(tracks, *, observed=OBSERVED, date=True, payload_time=False, token=TOKEN,
            host=qishui.API_HOST, status=200, code=0):
    payload = {'status_code': code, 'tracks': tracks}
    if payload_time and observed is not None:
        payload['status_info'] = {'now_ts_ms': int(observed * 1000)}
    date_header = ('Date: ' + format_datetime(datetime.fromtimestamp(observed, timezone.utc),
                                             usegmt=True) + '\r\n'
                   if date and observed is not None else '')
    return ('POST https://' + host + '/luna/media_v2 HTTP/1.1\r\n'
            'x-tt-token: ' + token + '\r\nCookie: synthetic-status-cookie\r\n\r\n{}\r\n'
            'HTTP/1.1 ' + str(status) + ' status\r\n' + date_header
            + 'Content-Type: application/json\r\n\r\n'
            + json.dumps(payload)).encode('utf-8')


class CaptureAuthorizationStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='qishui-model-status-offline-')
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'synthetic.zip'
        self.service = {'host': qishui.API_HOST, 'headers': {'x-tt-token': TOKEN},
                        'cookies': [], 'common_params': {}}
        self.forbidden = []
        for target, name in ((media.httpx, 'Client'), (media, '_download'), (media, '_decode'),
                             (media, 'prepare_media'), (qishui, 'fetch_content_with_fallback')):
            manager = patch.object(target, name, side_effect=AssertionError('No external work'))
            self.forbidden.append(manager.start())
            self.addCleanup(manager.stop)

    def tearDown(self):
        for mock in self.forbidden:
            mock.assert_not_called()

    def write(self, records):
        with zipfile.ZipFile(self.path, 'w') as bundle:
            for index, raw in enumerate(records):
                bundle.writestr(str(index) + '.txt', raw)

    def inspect(self, records=None, *, now=NOW, service=None, artist=ARTIST):
        if records is not None:
            self.write(records)
        return media.inspect_capture_authorization(str(self.path),
            self.service if service is None else service, artist, now=now)

    def test_current_full_model_and_public_contract(self):
        out = self.inspect([capture([track()])])
        self.assertEqual(set(out), FIELDS)
        self.assertEqual(out['status'], 'available')
        self.assertEqual(out['valid_full_track_count'], 1)
        self.assertEqual(out['valid_preview_track_count'], 0)
        self.assertEqual(out['expired_track_count'], 0)
        self.assertEqual(out['checked_at'], '2026-11-30T12:00:00+08:00')
        self.assertEqual(out['latest_expiry_at'], '2026-11-30T12:01:00+08:00')
        public = json.dumps(out)
        for private in (TOKEN, KEY, URL, TRACK, ARTIST, 'synthetic-status-cookie',
                        'synthetic-private-signature', 'player_info', 'video_model'):
            self.assertNotIn(private, public)

    def test_default_now_uses_current_clock(self):
        self.write([capture([track()])])
        with patch.object(media.time, 'time', return_value=NOW):
            out = media.inspect_capture_authorization(str(self.path), self.service, ARTIST)
        self.assertEqual(out['checked_at'], '2026-11-30T12:00:00+08:00')
        self.assertEqual(out['status'], 'available')

    def test_expired_requires_model_valid_at_real_server_time(self):
        out = self.inspect([capture([track(expiry=NOW - 60)])])
        self.assertEqual(out['status'], 'expired')
        self.assertEqual(out['expired_track_count'], 1)
        self.assertEqual(out['latest_expiry_at'], '2026-11-30T11:59:00+08:00')
        for observed in (None, NOW):
            with self.subTest(observed=observed):
                unknown = self.inspect([capture([track(expiry=NOW - 60)], observed=observed)])
                self.assertEqual(unknown['status'], 'unavailable')
                self.assertEqual(unknown['expired_track_count'], 0)
                self.assertIsNone(unknown['latest_expiry_at'])

    def test_payload_server_time_can_establish_historical_eligibility(self):
        out = self.inspect([capture([track(expiry=NOW - 60)], date=False, payload_time=True)])
        self.assertEqual(out['status'], 'expired')
        self.assertEqual(out['expired_track_count'], 1)

    def test_expiry_equal_to_now_is_expired(self):
        for which in ('player', 'model', 'both'):
            with self.subTest(which=which):
                value = track()
                if which in ('player', 'both'):
                    value['player_info']['expire_at'] = NOW
                if which in ('model', 'both'):
                    model = json.loads(value['player_info']['video_model'])
                    model['url_expire'] = NOW
                    value['player_info']['video_model'] = json.dumps(model)
                out = self.inspect([capture([value])])
                self.assertEqual(out['status'], 'expired')
                self.assertEqual(out['expired_track_count'], 1)
                self.assertEqual(out['latest_expiry_at'], '2026-11-30T12:00:00+08:00')

    def test_distinct_tracks_full_preferred_over_preview_and_current_over_expired(self):
        old = track(expiry=NOW - 60)
        full = track()
        short = track(preview=True)
        another = track('44444444444444444444', preview=True)
        dead = track('55555555555555555555', expiry=NOW - 30)
        raw = capture([old, full, short, another, dead, deepcopy(dead)])
        out = self.inspect([raw, raw])
        self.assertEqual(out['status'], 'available')
        self.assertEqual(out['valid_full_track_count'], 1)
        self.assertEqual(out['valid_preview_track_count'], 1)
        self.assertEqual(out['expired_track_count'], 1)

    def test_preview_is_counted_separately(self):
        out = self.inspect([capture([track(preview=True)])])
        self.assertEqual(out['status'], 'available')
        self.assertEqual(out['valid_full_track_count'], 0)
        self.assertEqual(out['valid_preview_track_count'], 1)

    def test_exact_host_token_and_artist_binding(self):
        cases = [capture([track()], token='other-token'),
                 capture([track()], host=qishui.TASK_HOST),
                 capture([track()], host='api3-lq.qishui.com.evil.test'),
                 capture([track(artist='99999999999999999999')])]
        for raw in cases:
            with self.subTest(raw_length=len(raw)):
                out = self.inspect([raw])
                self.assertEqual(out['status'], 'unavailable')
                self.assertEqual(out['valid_full_track_count'], 0)
        for service in ({}, {'host': qishui.TASK_HOST, 'headers': {'x-tt-token': TOKEN}},
                        {'host': qishui.API_HOST, 'headers': {}},
                        {'host': qishui.API_HOST, 'headers': {'x-tt-token': 1}}):
            self.assertEqual(self.inspect([capture([track()])], service=service)['status'], 'unavailable')

    def test_http_and_business_failures_are_not_models(self):
        for kwargs in ({'status': 403}, {'code': 9}, {'code': True}):
            with self.subTest(kwargs=kwargs):
                out = self.inspect([capture([track()], **kwargs)])
                self.assertEqual(out['status'], 'unavailable')

    def test_malformed_or_restricted_model_is_not_reported_expired(self):
        cases = []
        for key, value in (('preview', {'duration': 1000}),
                           ('label_info', {'only_vip_playable': True}),
                           ('artists', [])):
            item = track(expiry=NOW - 60)
            item[key] = value
            cases.append(item)
        item = track(expiry=NOW - 60)
        item['player_info']['video_model'] = '{invalid'
        cases.append(item)
        for key, value in (('main_url', 'https://evil.test/audio'),
                           ('encrypt_info', {'spade_a': 'malformed-private-value'})):
            item = track(expiry=NOW - 60)
            model = json.loads(item['player_info']['video_model'])
            model['video_list'][0][key] = value
            item['player_info']['video_model'] = json.dumps(model)
            cases.append(item)
        for item in cases:
            out = self.inspect([capture([item])])
            self.assertEqual(out['status'], 'unavailable')
            self.assertEqual(out['expired_track_count'], 0)

    def test_missing_invalid_or_bounded_capture_is_unavailable(self):
        self.assertEqual(self.inspect()['status'], 'unavailable')
        self.path.write_bytes(b'not-a-zip')
        self.assertEqual(self.inspect()['status'], 'unavailable')
        self.write([capture([track()])])
        with patch.object(media.qishui_capture, 'MAX_MEMBERS', 0):
            self.assertEqual(self.inspect()['status'], 'unavailable')

    def test_archive_error_after_valid_record_does_not_publish_partial_scan(self):
        def partial(_):
            yield capture([track()])
            raise ValueError('synthetic-private-error')
        with patch.object(media, '_capture_members', side_effect=partial):
            out = self.inspect()
        self.assertEqual(out['status'], 'unavailable')
        self.assertEqual(out['valid_full_track_count'], 0)
        self.assertIsNone(out['latest_expiry_at'])
        self.assertNotIn('synthetic-private-error', json.dumps(out))

    def test_invalid_now_never_raises_or_returns_material(self):
        for value in (float('nan'), float('inf'), True, 'timestamp', 1e300, 10 ** 1000):
            with self.subTest(now=str(value)):
                out = self.inspect([capture([track()])], now=value)
                self.assertEqual(out['status'], 'unavailable')
                self.assertIsNone(out['checked_at'])
                self.assertEqual(set(out), FIELDS)


if __name__ == '__main__':
    unittest.main()
