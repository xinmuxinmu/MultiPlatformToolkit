"""Fresh event tests using synthetic credentials and MockTransport only."""
import copy
import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
import zipfile

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.douyin_fans import qishui, qishui_log_decode as decode
from modules.douyin_fans import qishui_listening_telemetry as telemetry


class QishuiListeningTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive = Path(self.temp.name) / 'synthetic.zip'
        self.service = {'host': qishui.API_HOST, 'headers': {'x-tt-token': 'synthetic-token'}}
        self.identity = {'aid': 8478, 'app_name': 'luna', 'device_id': 'synthetic-device',
                         'install_id': 'synthetic-install', 'cdid': 'synthetic-cdid',
                         'custom': {'openid': 'synthetic-openid', 'user_login_status': 1}}
        self.account = {'user_id': 12345, 'uid': 12345, 'event': 'audio_finish',
                        'session_id': 'old-captured-session', 'local_time_ms': 123,
                        'params': {'duration': 9999999, 'risk_result': 'old-private-risk'}}
        self.context = telemetry._Context({'x-tt-token': 'synthetic-token'}, self.identity, 12345)
        self.start = 2000000000.0
        self.now = patch.object(telemetry.time, 'time', return_value=self.start).start()
        self.addCleanup(patch.stopall)
        self.kwargs = {'track_id': '33', 'artist_id': '11', 'anchor_uid': '22',
                       'session_id': str(uuid.uuid4()), 'started_at': self.start,
                       'duration_ms': 5000, 'is_preview': False}
        self.payloads = []
        self.requests = []
        def handle(request):
            self.requests.append(request)
            payload, _, _ = decode._decoded_json(request.content)
            self.payloads.append(payload)
            return httpx.Response(200, content=self.response(payload))
        self.transport = httpx.MockTransport(handle)

    @staticmethod
    def response(request_payload, **kwargs):
        answer = {'message': 'success', 'user_is_auth': 1, 'user_is_login': 1,
                  'private-server-field': 'must-not-escape', **kwargs}
        raw = gzip.compress(json.dumps(answer).encode())
        padding = 16 - len(raw) % 16
        encryptor = Cipher(algorithms.AES(request_payload['key'].encode()),
                           modes.CBC(request_payload['iv'].encode())).encryptor()
        return encryptor.update(raw + bytes((padding,)) * padding) + encryptor.finalize()

    def write_capture(self, *, token='synthetic-token', identity=None, events=None, host=None):
        raw = telemetry._encode(events or [self.account], identity or self.identity)
        text = ('POST https://' + (host or telemetry.LOG_HOST) + telemetry.LOG_PATH + ' HTTP/1.1\r\n'
                'x-tt-token: ' + token + '\r\ncontent-length: ' + str(len(raw)) + '\r\n'
                'cookie: synthetic-cookie\r\nuser-agent: old-ios-agent\r\nx-gorgon: old-signature\r\n\r\n'
                + raw.decode('latin1') + '\r\nHTTP/1.1 200 OK\r\n\r\n')
        with zipfile.ZipFile(self.archive, 'w') as bundle:
            bundle.writestr('log.txt', text.encode('utf-8'))

    def start_event(self, **kwargs):
        return telemetry.send_start(self.context, **{**self.kwargs, **kwargs}, transport=self.transport)

    def finish_event(self, **kwargs):
        self.now.return_value = self.start + 5.2
        return telemetry.send_finish(self.context, **{**self.kwargs, 'ended_at': self.start + 5.2,
                                     'measured_seconds': 5, **kwargs}, transport=self.transport)

    def test_load_context_uses_only_same_token_authentication_binding(self):
        self.write_capture()
        context = telemetry.load_context(self.archive, self.service)
        self.assertEqual(context.identity, self.identity)
        self.assertEqual(context.user_id, 12345)
        self.assertEqual(set(context.headers), {'x-tt-token', 'cookie'})
        self.assertEqual(context.sessions, {})
        for private in ('synthetic-token', 'synthetic-openid', 'synthetic-device', '12345'):
            self.assertNotIn(private, repr(context))

    def test_wrong_token_or_host_is_not_adopted(self):
        for token, host in [('other-token', telemetry.LOG_HOST), ('synthetic-token', 'evil.test')]:
            with self.subTest(token=token):
                self.write_capture(token=token, host=host)
                with self.assertRaisesRegex(ValueError, '^matching_log_session_unavailable$'):
                    telemetry.load_context(self.archive, self.service)

    def test_missing_device_or_custom_binding_fails_closed(self):
        for key in ('device_id', 'install_id', 'cdid', 'custom'):
            identity = copy.deepcopy(self.identity)
            identity.pop(key)
            self.write_capture(identity=identity)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'matching_log_session_unavailable'):
                telemetry.load_context(self.archive, self.service)

    def test_mixed_or_mismatched_user_ids_are_rejected(self):
        for events in [[self.account, {**self.account, 'user_id': 67890}],
                       [{**self.account, 'uid': 67890}]]:
            self.write_capture(events=events)
            with self.assertRaisesRegex(ValueError, 'matching_log_session_unavailable'):
                telemetry.load_context(self.archive, self.service)

    def test_current_start_has_new_session_and_honest_platform(self):
        receipt = self.start_event()
        self.assertTrue(receipt['accepted'])
        self.assertEqual(set(receipt), {'http_status', 'accepted', 'task_credit_verified', 'error', 'user_is_auth', 'user_is_login'})
        self.assertFalse(receipt['task_credit_verified'])
        payload = self.payloads[0]
        self.assertEqual(payload['header']['device_platform'], 'windows')
        self.assertEqual(payload['header']['request_from'], 'external_measured_player')
        self.assertEqual([e['event'] for e in payload['event_v3']], ['audio_play', 'audio_play_start'])
        self.assertTrue(all(e['session_id'] == self.kwargs['session_id'] for e in payload['event_v3']))
        self.assertTrue(all(e['params']['volume'] == 0.0 for e in payload['event_v3']))
        self.assertNotIn('old-captured-session', json.dumps(payload))
        self.assertNotIn('old-private-risk', json.dumps(payload))
        self.assertNotIn('x-gorgon', self.requests[0].headers)
        self.assertEqual(self.requests[0].url.host, telemetry.LOG_HOST)
        self.assertEqual(self.requests[0].url.params['device_platform'], 'windows')

    def test_finish_reports_only_measured_time_and_schema_roles(self):
        self.start_event()
        result = self.finish_event(measured_seconds=4.999)
        self.assertTrue(result['accepted'])
        events = self.payloads[1]['event_v3']
        self.assertEqual([e['event'] for e in events], ['audio_over', 'audio_finish', 'audio_play_end'])
        params = events[1]['params']
        self.assertEqual(params['duration'], 4999)
        self.assertEqual(params['duration_v2'], 4999)
        self.assertEqual(params['group_duration'], 4999)
        self.assertEqual(params['total_duration'], 5000)
        self.assertEqual(params['artist_id'], '22')
        self.assertEqual(params['author_id'], '22')
        self.assertEqual(params['anchor_id'], '11')

    def test_duplicate_start_or_finish_never_resends(self):
        self.start_event()
        with self.assertRaisesRegex(ValueError, 'start_already_attempted'):
            self.start_event()
        self.finish_event()
        with self.assertRaisesRegex(ValueError, 'finish_already_attempted'):
            self.finish_event()
        self.assertEqual(len(self.requests), 2)

    def test_network_error_is_ambiguous_and_is_not_retried(self):
        calls = []
        def fail(request):
            calls.append(request)
            raise httpx.ReadTimeout('synthetic-private-url-or-token')
        self.transport = httpx.MockTransport(fail)
        result = self.start_event()
        self.assertFalse(result['accepted'])
        self.assertEqual(result['error'], 'transport_unconfirmed')
        self.assertNotIn('synthetic-private', json.dumps(result))
        with self.assertRaisesRegex(ValueError, 'already_attempted'):
            self.start_event()
        self.assertEqual(len(calls), 1)

    def test_redirect_does_not_forward_credentials(self):
        calls = []
        def redirect(request):
            calls.append(request)
            return httpx.Response(302, headers={'location': 'https://evil.test/a'})
        self.transport = httpx.MockTransport(redirect)
        result = self.start_event()
        self.assertFalse(result['accepted'])
        self.assertEqual(result['error'], 'http_unconfirmed')
        self.assertEqual(len(calls), 1)

    def test_encrypted_server_fields_are_not_public(self):
        receipt = self.start_event()
        serialized = json.dumps(receipt)
        for private in ('must-not-escape', 'synthetic-token', 'synthetic-openid', 'synthetic-device', 'key', 'iv'):
            self.assertNotIn(private, serialized)

    def test_invalid_or_unauthenticated_receipt_never_proves_credit(self):
        self.transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b'not-encrypted'))
        result = self.start_event()
        self.assertFalse(result['accepted'])
        self.assertFalse(result['task_credit_verified'])

    def test_auth_flags_are_separate_from_collection_acceptance(self):
        def answer(request):
            payload, _, _ = decode._decoded_json(request.content)
            return httpx.Response(200, content=self.response(payload, user_is_auth=0, user_is_login=0))
        self.transport = httpx.MockTransport(answer)
        result = self.start_event()
        self.assertTrue(result['accepted'])
        self.assertEqual(result['user_is_auth'], 0)
        self.assertFalse(result['task_credit_verified'])

    def test_finish_without_matching_start_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'start_unmatched'):
            self.finish_event()
        self.assertEqual(self.requests, [])

    def test_finish_track_or_duration_drift_is_blocked(self):
        self.start_event()
        for overrides in ({'track_id': '44'}, {'duration_ms': 6000}, {'is_preview': True}):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, 'start_unmatched'):
                self.finish_event(**overrides)
        self.assertEqual(len(self.requests), 1)

    def test_duration_larger_than_wall_or_media_and_nonfinite_rejected(self):
        self.start_event()
        for overrides in ({'measured_seconds': 6}, {'ended_at': self.start + 4},
                          {'measured_seconds': float('nan')}, {'ended_at': float('inf')},
                          {'measured_seconds': -1}, {'measured_seconds': True}):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, 'measurement_unconfirmed'):
                self.finish_event(**overrides)
        self.assertEqual(len(self.requests), 1)

    def test_stale_start_or_finish_not_sent(self):
        with self.assertRaisesRegex(ValueError, 'start_not_current'):
            self.start_event(started_at=self.start - 100)
        self.start_event()
        self.now.return_value = self.start + 100
        with self.assertRaisesRegex(ValueError, 'measurement_unconfirmed'):
            telemetry.send_finish(self.context, **self.kwargs, ended_at=self.start + 5.2,
                                  measured_seconds=5, transport=self.transport)
        self.assertEqual(len(self.requests), 1)

    def test_invalid_ids_uuid_or_types_do_not_send(self):
        for overrides in ({'track_id': '../33'}, {'session_id': 'old-session'},
                          {'duration_ms': True}, {'is_preview': 1}, {'started_at': float('inf')}):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, 'parameters_invalid'):
                self.start_event(**overrides)
        self.assertEqual(self.requests, [])

    def test_response_size_limit_is_bounded(self):
        self.transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b'x' * (decode.MAX_ENCRYPTED_BYTES + 1)))
        result = self.start_event()
        self.assertFalse(result['accepted'])
        self.assertEqual(result['error'], 'response_limit')


if __name__ == '__main__':
    unittest.main()
