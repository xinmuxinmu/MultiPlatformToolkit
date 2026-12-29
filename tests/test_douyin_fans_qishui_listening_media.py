"""Synthetic, offline tests; no real account, network or playback."""
import base64
import copy
from fractions import Fraction
import io
import json
from pathlib import Path
import sys
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.douyin_fans import qishui, qishui_listening_media as media


def encoded_key(key='0123456789abcdef0123456789abcdef'):
    target = b'0' + key.encode('ascii')
    inner = bytearray()
    for index, value in enumerate(target):
        prior = (b'\xfa\x55' + inner)[index]
        inner.append((value + index.bit_count() + 21) ^ prior)
    return base64.b64encode(bytes((48 ^ inner[0] ^ inner[1],)) + inner).decode('ascii')


class QishuiListeningMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive = Path(self.temp.name) / 'synthetic.zip'
        self.service = {'host': qishui.API_HOST, 'headers': {'x-tt-token': 'synthetic-token'},
                        'cookies': [], 'common_params': {}}
        self.model = {'url_expire': 2000001000, 'video_duration': 5.0,
                      'video_list': [{'main_url': 'https://sample.douyinvod.com/audio?signature=private-value',
                                      'encrypt_info': {'spade_a': encoded_key()}}]}
        self.track = {'id': '33', 'duration': 5000, 'artists': [{'id': '11'}],
                      'label_info': {}, 'preview': {}, 'audition_info': {},
                      'player_info': {'video_model_type': 1, 'expire_at': 2000001000,
                                      'video_model': json.dumps(self.model)}}
        self.content = {'artist': {'id': '11', 'anchor_uid': '22'},
                        'tracks': [{'id': '33', 'artist_ids': ['11']}]}
        self.fetch = patch.object(qishui, 'fetch_content', return_value=self.content).start()
        self.addCleanup(patch.stopall)
        self.requests = []
        def request(req):
            self.requests.append(req)
            return httpx.Response(200, content=b'synthetic-encrypted-media')
        self.transport = httpx.MockTransport(request)
        self.pcm = b'\x01\x00\x02\x00' * (44100 * 5)
        self.decoder_calls = []
        def decoder(data, key, seconds):
            self.decoder_calls.append((data, key, seconds))
            return self.pcm
        self.decoder = decoder

    def write_capture(self, *, token='synthetic-token', host=None, status=200):
        payload = {'tracks': [self.track], 'status_code': 0}
        raw = ('POST https://' + (host or qishui.API_HOST) + '/luna/catalogue HTTP/1.1\r\n'
               'x-tt-token: ' + token + '\r\nCookie: synthetic-private-cookie\r\n\r\n{}\r\n'
               'HTTP/1.1 ' + str(status) + ' status\r\nContent-Type: application/json\r\n\r\n'
               + json.dumps(payload)).encode('utf-8')
        with zipfile.ZipFile(self.archive, 'w') as bundle:
            bundle.writestr('capture.txt', raw)

    def run_prepare(self, **kwargs):
        self.write_capture()
        return media.prepare_media(self.archive, self.service, '11', '33', anchor_uid='22',
                                   now=2000000000, transport=self.transport,
                                   decoder=kwargs.pop('decoder', self.decoder), **kwargs)

    def test_prepares_authorized_pcm_and_only_safe_return_fields(self):
        result = self.run_prepare()
        self.assertEqual(set(result), {'pcm', 'duration_seconds', 'duration_ms', 'is_preview'})
        self.assertEqual(result['pcm'], self.pcm)
        self.assertEqual(result['duration_seconds'], 5)
        self.assertFalse(result['is_preview'])
        self.assertEqual(self.decoder_calls[0][1], '0123456789abcdef0123456789abcdef')
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn('cookie', self.requests[0].headers)
        self.assertNotIn('x-tt-token', self.requests[0].headers)

    def test_public_metadata_fallback_keeps_private_media_authorization_required(self):
        patch.stopall()
        main = {'id': '33', 'name': 'Synthetic song', 'duration': 5000,
                'artists': [{'id': '11'}], 'player_info': {'private': 'discard'}}
        html = '<script>_ROUTER_DATA = ' + json.dumps({'loaderData': {'track_page': {
            'track_id': '33', 'audioWithLyricsOption': {
                'track_id': '33', 'trackInfo': main, 'hasCopyright': True,
                'status_code': 0, 'artistTracks': []}}}}) + ';</script>'
        for permitted in (False, True):
            with self.subTest(permitted=permitted), patch.object(qishui.time, 'sleep'):
                requests = []
                self.track['label_info'] = {} if permitted else {'only_vip_playable': True}
                self.write_capture()

                def handler(request):
                    requests.append((request.url.host, request.url.path))
                    if request.url.host == qishui.API_HOST:
                        self.assertEqual(request.headers['x-tt-token'], 'synthetic-token')
                        if request.url.path.endswith('/info'):
                            return httpx.Response(200, json={'status_code': 0, 'artist_info': {
                                'id': '11', 'name': 'Artist', 'user': {'id': '22'}}})
                        self.assertEqual(request.method, 'POST')
                        return httpx.Response(200, content=b'')
                    self.assertNotIn('cookie', request.headers)
                    self.assertNotIn('x-tt-token', request.headers)
                    if request.url.host == 'music.douyin.com':
                        self.assertEqual(dict(request.url.params), {'track_id': '33'})
                        return httpx.Response(200, text=html)
                    self.assertTrue(permitted)
                    self.assertEqual(request.url.host, 'sample.douyinvod.com')
                    return httpx.Response(200, content=b'synthetic-encrypted-media')

                kwargs = {'anchor_uid': '22', 'now': 2000000000,
                          'transport': httpx.MockTransport(handler), 'decoder': self.decoder}
                # Only the empty catalogue read retries, twice, before public fallback.
                expected = [(qishui.API_HOST, '/luna/artists/11/info')]
                expected.extend([(qishui.API_HOST, '/luna/artists/11/tracks')] * 3)
                expected.append(('music.douyin.com', '/qishui/share/track'))
                if permitted:
                    result = media.prepare_media(self.archive, self.service, '11', '33', **kwargs)
                    self.assertEqual(result['pcm'], self.pcm)
                    expected.append(('sample.douyinvod.com', '/audio'))
                else:
                    with self.assertRaisesRegex(ValueError, '^authorized_media_unavailable$'):
                        media.prepare_media(self.archive, self.service, '11', '33', **kwargs)
                self.assertEqual(requests, expected)

    def test_base64_url_is_supported(self):
        self.model['video_list'][0]['main_url'] = base64.b64encode(b'https://sample.douyinvod.com/audio').decode()
        self.track['player_info']['video_model'] = json.dumps(self.model)
        self.assertEqual(self.run_prepare()['duration_seconds'], 5)

    def test_explicit_public_preview_fallback_only_after_live_target_check(self):
        self.write_capture()
        prepared = {'pcm': self.pcm, 'duration_seconds': 5.0, 'duration_ms': 20000,
                    'is_preview': True, 'source': 'official_public_preview'}
        with patch('modules.douyin_fans.qishui_public_preview.prepare_preview',
                   return_value=prepared) as public:
            result = media.prepare_media(self.archive, self.service, '11', '33', anchor_uid='22',
                now=2000002000, transport=self.transport, allow_public_preview=True)
            self.assertEqual(result, prepared)
            public.assert_called_once_with('11', '33', transport=self.transport)
            self.assertEqual(self.requests, [])
            public.reset_mock()
            self.content['artist']['anchor_uid'] = '99'
            with self.assertRaisesRegex(ValueError, '^listening_media_target_unverified$'):
                media.prepare_media(self.archive, self.service, '11', '33', anchor_uid='22',
                    now=2000002000, transport=self.transport, allow_public_preview=True)
            public.assert_not_called()

    def test_public_preview_is_opt_in_and_never_replaces_valid_capture(self):
        self.write_capture()
        with patch('modules.douyin_fans.qishui_public_preview.prepare_preview') as public:
            for enabled in (False, 1, 'true'):
                with self.subTest(enabled=enabled), self.assertRaisesRegex(ValueError, '^authorized_media_unavailable$'):
                    media.prepare_media(self.archive, self.service, '11', '33', anchor_uid='22',
                        now=2000002000, transport=self.transport, allow_public_preview=enabled)
            result = media.prepare_media(self.archive, self.service, '11', '33', anchor_uid='22',
                now=2000000000, transport=self.transport, decoder=self.decoder, allow_public_preview=True)
            self.assertFalse(result['is_preview'])
            public.assert_not_called()

    def test_preview_keeps_catalogue_duration_separate(self):
        self.track['player_info']['video_model_type'] = 2
        self.track['duration'] = 20000
        self.track['label_info']['only_vip_playable'] = True
        self.track['preview'] = {'duration': 5000}
        result = self.run_prepare()
        self.assertTrue(result['is_preview'])
        self.assertEqual(result['duration_seconds'], 5)
        self.assertEqual(result['duration_ms'], 20000)

    def test_wrong_token_or_host_has_no_media_request(self):
        for token, host in [('other-token', qishui.API_HOST), ('synthetic-token', 'example.com')]:
            with self.subTest(token=token, host=host):
                self.write_capture(token=token, host=host)
                with self.assertRaisesRegex(ValueError, '^authorized_media_unavailable$'):
                    media.prepare_media(self.archive, self.service, '11', '33', now=2000000000,
                                        transport=self.transport, decoder=self.decoder)
        self.assertEqual(self.requests, [])

    def test_failed_captured_business_or_http_response_is_not_authorization(self):
        self.write_capture(status=403)
        with self.assertRaisesRegex(ValueError, 'authorized_media_unavailable'):
            media.prepare_media(self.archive, self.service, '11', '33', now=2000000000)
        self.assertEqual(self.requests, [])

    def test_full_vip_or_preview_ambiguity_is_rejected(self):
        for field, value in [('label_info', {'only_vip_playable': True}),
                             ('label_info', {'only_vip_playable': 'true'}),
                             ('preview', {'duration': 1000}), ('audition_info', {'duration': 1000})]:
            with self.subTest(field=field):
                before = copy.deepcopy(self.track)
                self.track[field] = value
                with self.assertRaisesRegex(ValueError, 'authorized_media_unavailable'):
                    self.run_prepare()
                self.track = before
        self.assertEqual(self.requests, [])

    def test_both_expiry_checks_required(self):
        self.track['player_info']['expire_at'] = 1999999999
        with self.assertRaisesRegex(ValueError, 'authorized_media_unavailable'):
            self.run_prepare()
        self.track['player_info']['expire_at'] = 2000001000
        self.model['url_expire'] = 1999999999
        self.track['player_info']['video_model'] = json.dumps(self.model)
        with self.assertRaisesRegex(ValueError, 'authorized_media_unavailable'):
            self.run_prepare()

    def test_wrong_live_artist_anchor_or_track_blocks_download(self):
        alternatives = [({}, []), ({'id': '11', 'anchor_uid': '99'}, self.content['tracks']),
                        (self.content['artist'], [{'id': '33', 'artist_ids': ['99']}])]
        for artist, tracks in alternatives:
            self.fetch.return_value = {'artist': artist, 'tracks': tracks}
            with self.assertRaisesRegex(ValueError, '^listening_media_target_unverified$'):
                self.run_prepare()
        self.assertEqual(self.requests, [])

    def test_wrong_captured_artist_blocks_download(self):
        self.track['artists'] = [{'id': '99'}]
        with self.assertRaisesRegex(ValueError, 'authorized_media_unavailable'):
            self.run_prepare()

    def test_unsafe_media_urls_are_rejected_without_requests(self):
        for url in ['http://sample.douyinvod.com/a', 'https://douyinvod.com.evil.test/a',
                    'https://evil.test/a', 'https://a.douyinvod.com:444/a',
                    'https://user:password@a.douyinvod.com/a', 'https://a.douyinvod.com/a#fragment']:
            self.model['video_list'][0]['main_url'] = url
            self.track['player_info']['video_model'] = json.dumps(self.model)
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, '^authorized_media_unavailable$'):
                self.run_prepare()
        self.assertEqual(self.requests, [])

    def test_redirect_is_not_followed(self):
        self.transport = httpx.MockTransport(lambda request: httpx.Response(302, headers={'location': 'https://evil.test/a'}))
        with self.assertRaisesRegex(ValueError, '^authorized_media_download_failed$'):
            self.run_prepare()
        self.assertEqual(self.decoder_calls, [])

    def test_oversize_download_is_rejected_before_decoder(self):
        self.transport = httpx.MockTransport(lambda request: httpx.Response(200, headers={'content-length': str(media.MAX_MEDIA_BYTES + 1)}, content=b'x'))
        with self.assertRaisesRegex(ValueError, '^authorized_media_download_failed$'):
            self.run_prepare()
        self.assertEqual(self.decoder_calls, [])

    def test_decode_duration_shape_or_silence_is_unconfirmed(self):
        for pcm in [b'', bytearray(self.pcm), self.pcm[:-1], self.pcm[:100], bytes(len(self.pcm))]:
            with self.subTest(length=len(pcm)), self.assertRaisesRegex(ValueError, 'authorized_media_decode_unconfirmed'):
                self.run_prepare(decoder=lambda *_: pcm)

    def test_decoder_errors_do_not_leak_private_values(self):
        def broken(*_):
            raise RuntimeError('private-key-and-signed-url')
        with self.assertRaisesRegex(ValueError, '^authorized_media_decode_failed$'):
            self.run_prepare(decoder=broken)

    def test_invalid_spade_has_no_download(self):
        self.model['video_list'][0]['encrypt_info']['spade_a'] = 'not base64'
        self.track['player_info']['video_model'] = json.dumps(self.model)
        with self.assertRaisesRegex(ValueError, 'authorized_media_unavailable'):
            self.run_prepare()
        self.assertEqual(self.requests, [])

    def test_archive_bounds_and_bad_zip_fail_closed(self):
        self.archive.write_bytes(b'not a zip')
        with self.assertRaisesRegex(ValueError, 'listening_capture_unavailable'):
            list(media._capture_members(self.archive))
        with zipfile.ZipFile(self.archive, 'w') as bundle:
            bundle.writestr('capture.txt', b'x' * 10000, compress_type=zipfile.ZIP_DEFLATED)
        with self.assertRaisesRegex(ValueError, 'listening_capture_unavailable'):
            list(media._capture_members(self.archive))

    def test_duplicate_token_header_is_not_adopted(self):
        url, headers = media._request_head('POST https://example.test/ HTTP/1.1\r\nx-tt-token: a\r\nx-tt-token: b\r\n\r\n')
        self.assertIsNone(url)
        self.assertEqual(headers, {})

    def test_invalid_service_and_nonfinite_clock_fail_before_content_fetch(self):
        for service, now in [({'host': 'example.test'}, 2000000000), (self.service, float('nan'))]:
            with self.assertRaisesRegex(ValueError, 'listening_media_context_invalid'):
                media.prepare_media(self.archive, service, '11', '33', now=now)
        self.fetch.assert_not_called()

    def test_optional_pyav_decodes_generated_cenc_mp4_in_memory(self):
        try:
            import av
        except ImportError:
            self.skipTest('Optional in-process decoder is not installed.')
        stream_data = io.BytesIO()
        with av.open(stream_data, mode='w', format='mp4', options={
                'encryption_scheme': 'cenc-aes-ctr', 'encryption_key': '0' * 32,
                'encryption_kid': '1' * 32}) as container:
            stream = container.add_stream('aac', rate=44100)
            stream.layout = 'stereo'
            total = 44100 * 5
            for start in range(0, total, 1024):
                count = min(1024, total - start)
                frame = av.AudioFrame(format='fltp', layout='stereo', samples=count)
                frame.sample_rate = 44100
                frame.pts, frame.time_base = start, Fraction(1, 44100)
                for plane in frame.planes:
                    plane.update(struct.pack('<f', 0.1) * count)
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode(None):
                container.mux(packet)
        result = media._decode(stream_data.getvalue(), '0' * 32, 5.0)
        self.assertIs(type(result), bytes)
        self.assertEqual(len(result), 5 * media.PCM_BYTES_PER_SECOND)
        self.assertTrue(any(result))


if __name__ == '__main__':
    unittest.main()
