"""Synthetic anonymous preview requests and in-memory audio; no real playback."""
from fractions import Fraction
import gzip
import io
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.douyin_fans import qishui_public_content as public
from modules.douyin_fans import qishui_public_preview as preview

ARTIST, TRACK = '123456789', '234567890'
SECRET = 'synthetic-private-preview-secret'


def payload():
    return {'loaderData': {'track_page': {
        'track_id': TRACK, 'audioWithLyricsOption': {
            'track_id': TRACK, 'status_code': 0, 'hasCopyright': True, 'encrypt': False,
            'duration': 30.0, 'previewStart': 10.0, 'previewEnd': 15.0,
            'offsetStart': 10.0, 'offsetDuration': 5.0,
            'url': 'https://sample.douyinvod.com/clip?signature=' + SECRET,
            'trackInfo': {'id': TRACK, 'duration': 30000,
                          'artists': [{'id': ARTIST, 'name': 'Synthetic artist'}]},
        }}}}


def html(data=None, suffix=';'):
    return '<script>_ROUTER_DATA = ' + json.dumps(payload() if data is None else data) + suffix + '</script>'


class Chunks(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks, self.reads, self.closed = chunks, 0, False

    def __iter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    def close(self):
        self.closed = True


def generated_mp4(seconds=5, *, start_seconds=0, silent=False, rate=44100, layout='stereo'):
    import av
    target = io.BytesIO()
    with av.open(target, mode='w', format='mp4') as container:
        stream = container.add_stream('aac', rate=rate)
        stream.layout = layout
        total = int(rate * seconds)
        for start in range(0, total, 1024):
            count = min(1024, total - start)
            frame = av.AudioFrame(format='fltp', layout=layout, samples=count)
            frame.sample_rate = rate
            frame.pts, frame.time_base = int(start_seconds * rate) + start, Fraction(1, rate)
            for plane in frame.planes:
                plane.update(struct.pack('<f', 0 if silent else .1) * count)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return target.getvalue()


class PublicPreviewTests(unittest.TestCase):
    def setUp(self):
        self.data = payload()
        self.page = None
        self.requests = []
        self.decoder_calls = []
        self.pcm = b'\x01\x00\x02\x00' * (44100 * 5)

        def decoder(data, seconds):
            self.decoder_calls.append((data, seconds))
            return self.pcm
        self.decoder = decoder

    @property
    def audio(self):
        return self.data['loaderData']['track_page']['audioWithLyricsOption']

    def fetch(self, handler=None, decoder=True):
        def default(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=self.page if self.page is not None else html(self.data),
                                      headers={'set-cookie': 'private=' + SECRET + '; Domain=.douyin.com; Path=/'})
            return httpx.Response(200, content=b'synthetic-preview-media')

        def record(request):
            self.requests.append(request)
            return (handler or default)(request)
        return preview.prepare_preview(ARTIST, TRACK, transport=httpx.MockTransport(record),
                                       decoder=self.decoder if decoder is True else decoder)

    def unavailable(self, *, handler=None):
        with self.assertRaisesRegex(ValueError, '^public_preview_unavailable$') as caught:
            self.fetch(handler)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(self.decoder_calls, [])
        self.assertLessEqual(len(self.requests), 1)

    def test_fresh_anonymous_clip_has_only_execution_material_and_provenance(self):
        result = self.fetch()
        self.assertEqual(set(result), {'pcm', 'duration_seconds', 'duration_ms', 'is_preview', 'source'})
        self.assertEqual(result['pcm'], self.pcm)
        self.assertEqual(result['duration_seconds'], 5)
        self.assertEqual(result['duration_ms'], 30000)
        self.assertIs(result['is_preview'], True)
        self.assertEqual(result['source'], 'official_public_preview')
        self.assertEqual(self.decoder_calls, [(b'synthetic-preview-media', 5.0)])
        self.assertNotIn(SECRET, str({k: v for k, v in result.items() if k != 'pcm'}))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(str(self.requests[0].url).split('?')[0], public.ENDPOINT)
        self.assertEqual(dict(self.requests[0].url.params), {'track_id': TRACK})
        self.assertEqual(self.requests[1].url.host, 'sample.douyinvod.com')
        for request in self.requests:
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.content, b'')
            for name in request.headers:
                self.assertNotIn(name.lower(), ('cookie', 'authorization', 'referer'))
                self.assertFalse(name.lower().startswith(('x-', 'sdk-', 'passport-')))

    def test_each_preparation_fetches_new_page_and_media(self):
        self.fetch()
        self.fetch()
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(sum(r.url.host == 'music.douyin.com' for r in self.requests), 2)

    def test_invalid_context_does_not_request(self):
        transport = httpx.MockTransport(lambda request: self.fail('No request expected'))
        for artist, track in [(True, TRACK), (ARTIST, 'not-id'), ('', TRACK), (ARTIST, None)]:
            with self.subTest(artist=artist, track=track), self.assertRaisesRegex(ValueError, '^public_preview_unavailable$'):
                preview.prepare_preview(artist, track, transport=transport, decoder=self.decoder)

    def test_all_three_track_ids_and_artist_must_match(self):
        for place in ('page', 'audio', 'track', 'artist'):
            with self.subTest(place=place):
                self.setUp()
                if place == 'page':
                    self.data['loaderData']['track_page']['track_id'] = '99'
                elif place == 'audio':
                    self.audio['track_id'] = '99'
                elif place == 'track':
                    self.audio['trackInfo']['id'] = '99'
                else:
                    self.audio['trackInfo']['artists'] = [{'id': '99'}]
                self.unavailable()

    def test_copyright_status_and_encrypt_are_strict(self):
        for field, values in [('hasCopyright', [False, 1, 'true', None]),
                              ('status_code', [True, '0', 1, None]),
                              ('encrypt', [True, 0, 'false', None])]:
            for value in values:
                with self.subTest(field=field, value=value):
                    self.setUp()
                    self.audio[field] = value
                    self.unavailable()

    def test_preview_numbers_are_finite_real_numbers(self):
        for field in ('duration', 'previewStart', 'previewEnd', 'offsetStart', 'offsetDuration'):
            for value in (True, None, '5', float('nan'), float('inf')):
                with self.subTest(field=field, value=value):
                    self.setUp()
                    self.audio[field] = value
                    self.unavailable()

    def test_preview_bounds_and_offsets_are_explicit(self):
        changes = [
            {'previewStart': -1}, {'previewEnd': 35}, {'previewEnd': 10},
            {'previewEnd': 14.99, 'offsetDuration': 4.99},
            {'duration': 100, 'previewEnd': 100.01, 'offsetDuration': 90.01},
            {'offsetStart': 9.9}, {'offsetDuration': 5.1}, {'duration': 29.99},
        ]
        for changeset in changes:
            with self.subTest(changes=changeset):
                self.setUp()
                self.audio.update(changeset)
                self.unavailable()

    def test_track_duration_is_strict_milliseconds_and_consistent(self):
        for value in (True, None, 30000.0, '30000', 4999, 600001, 30002):
            with self.subTest(value=value):
                self.setUp()
                self.audio['trackInfo']['duration'] = value
                self.unavailable()

    def test_only_direct_https_official_media_host_is_allowed(self):
        urls = ['http://sample.douyinvod.com/a', 'https://douyinvod.com/a',
                'https://sample.douyinvod.com.evil.test/a', 'https://evil.test/a',
                'https://sample..douyinvod.com/a', 'https://sample.douyinvod.com./a',
                'https://user:secret@sample.douyinvod.com/a',
                'https://sample.douyinvod.com:444/a', 'https://sample.douyinvod.com/a#fragment',
                'https://sample.douyinvod.com/a\nCookie:private',
                'https://sample.douyinvod.com/含隐私', '//sample.douyinvod.com/a',
                'https://sample.douyinvod.com\\@evil.test/a']
        for value in urls:
            with self.subTest(value=value):
                self.setUp()
                self.audio['url'] = value
                self.unavailable()

    def test_duplicate_bootstrap_expression_and_json_keys_fail(self):
        pages = [html(self.data, '; _ROUTER_DATA={"extra":1};'),
                 html(self.data) + html(self.data), html(self.data, ' || {};'),
                 html(self.data).replace('"loaderData":', '"loaderData":{},"loaderData":', 1),
                 '<script>_ROUTER_DATA = JSON.parse(' + json.dumps(SECRET) + ');</script>']
        for page in pages:
            with self.subTest(page_kind=page[:50]):
                self.setUp()
                self.page = page
                self.unavailable()

    def test_empty_invalid_encoding_or_malformed_page_fails(self):
        for body in (b'', b'not-html', b'\xff\xfe', b'<script>_ROUTER_DATA = {'):
            with self.subTest(body=body):
                self.setUp()
                self.unavailable(handler=lambda request: httpx.Response(200, content=body))

    def test_page_redirect_and_http_errors_are_not_consumed_or_retried(self):
        for status in (302, 401, 429, 500):
            with self.subTest(status=status):
                self.setUp()
                stream = Chunks([SECRET.encode()])
                self.unavailable(handler=lambda request: httpx.Response(status, stream=stream,
                    headers={'location': 'https://evil.test/' + SECRET}))
                self.assertEqual(stream.reads, 0)
                self.assertTrue(stream.closed)

    def test_page_declared_streamed_and_gzip_size_limits(self):
        bodies = [
            lambda: httpx.Response(200, content=b'x', headers={'content-length': str(public.MAX_HTML_BYTES + 1)}),
            lambda: httpx.Response(200, stream=Chunks([b'x' * 65536] * 34)),
            lambda: httpx.Response(200, content=gzip.compress(b'x' * (public.MAX_HTML_BYTES + 1)), headers={'content-encoding': 'gzip'}),
        ]
        for response in bodies:
            with self.subTest(case=response):
                self.setUp()
                self.unavailable(handler=lambda request: response())

    def test_page_network_exception_is_redacted(self):
        def handler(request):
            raise httpx.ReadTimeout(SECRET + str(request.url), request=request)
        self.unavailable(handler=handler)

    def test_media_redirect_errors_and_oversize_fail_without_decode(self):
        responses = [
            lambda: httpx.Response(302, headers={'location': 'https://evil.test/' + SECRET}),
            lambda: httpx.Response(403, content=SECRET.encode()),
            lambda: httpx.Response(200, content=b''),
            lambda: httpx.Response(200, content=b'x', headers={'content-length': str(preview.MAX_MEDIA_BYTES + 1)}),
            lambda: httpx.Response(200, stream=Chunks([b'x' * 65536] * 258)),
            lambda: httpx.Response(200, content=gzip.compress(b'x' * (preview.MAX_MEDIA_BYTES + 1)), headers={'content-encoding': 'gzip'}),
        ]
        for response in responses:
            with self.subTest(case=response):
                self.setUp()
                def handler(request):
                    return httpx.Response(200, text=html(self.data)) if request.url.host == 'music.douyin.com' else response()
                with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$') as caught:
                    self.fetch(handler)
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.decoder_calls, [])

    def test_media_network_error_does_not_leak_signed_url(self):
        def handler(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data))
            raise httpx.ReadTimeout(SECRET + str(request.url), request=request)
        with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$') as caught:
            self.fetch(handler)
        self.assertNotIn(SECRET, str(caught.exception))

    def test_media_single_safe_redirect_preserves_clip_authorization(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                self.setUp()
                redirect_stream = Chunks([SECRET.encode()])
                def handler(request):
                    if request.url.host == 'music.douyin.com':
                        return httpx.Response(200, text=html(self.data))
                    if request.url.host == 'sample.douyinvod.com':
                        return httpx.Response(status, stream=redirect_stream,
                            headers={'location': 'https://final.douyinvod.com/clip?fresh=1'})
                    self.assertEqual(request.url.host, 'final.douyinvod.com')
                    self.assertEqual(dict(request.url.params), {'fresh': '1'})
                    return httpx.Response(200, content=b'synthetic-preview-media')
                result = self.fetch(handler)
                self.assertEqual(result['duration_seconds'], 5)
                self.assertEqual(result['duration_ms'], 30000)
                self.assertTrue(result['is_preview'])
                self.assertEqual(len(self.requests), 3)
                self.assertEqual(redirect_stream.reads, 0)
                self.assertTrue(redirect_stream.closed)

    def test_two_media_hops_use_new_anonymous_clients_without_cookie_inheritance(self):
        original_client = httpx.Client
        clients = []
        def independent_client(*args, **kwargs):
            clients.append(kwargs)
            self.assertFalse(kwargs['trust_env'])
            self.assertFalse(kwargs['follow_redirects'])
            self.assertNotIn('cookies', kwargs)
            self.assertNotIn('auth', kwargs)
            return original_client(*args, **kwargs)
        def handler(request):
            for name in ('cookie', 'authorization', 'referer', 'x-tt-token'):
                self.assertNotIn(name, request.headers)
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data), headers={
                    'set-cookie': 'page=' + SECRET + '; Domain=.douyinvod.com; Path=/'})
            if request.url.path == '/clip':
                return httpx.Response(302, headers={
                    'location': 'https://sample.douyinvod.com/hop-one',
                    'set-cookie': 'media=' + SECRET + '; Domain=.douyinvod.com; Path=/'})
            if request.url.path == '/hop-one':
                return httpx.Response(307, headers={
                    'location': 'https://final.douyinvod.com/hop-two',
                    'set-cookie': 'second=' + SECRET + '; Domain=.douyinvod.com; Path=/'})
            self.assertEqual(request.url.path, '/hop-two')
            return httpx.Response(200, content=b'synthetic-preview-media')
        with patch.object(preview.httpx, 'Client', side_effect=independent_client):
            result = self.fetch(handler)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(len(clients), 4)
        self.assertEqual(result['source'], 'official_public_preview')

    def test_page_still_rejects_even_a_same_official_host_redirect(self):
        self.unavailable(handler=lambda request: httpx.Response(302, headers={
            'location': public.ENDPOINT + '?track_id=' + TRACK}))
        self.assertEqual(len(self.requests), 1)

    def test_media_redirect_rejects_relative_cross_domain_and_malformed_locations(self):
        locations = ['/relative', '//final.douyinvod.com/clip',
            'http://final.douyinvod.com/clip', 'https://evil.test/clip',
            'https://final.douyinvod.com.evil.test/clip', 'https://douyinvod.com/clip',
            'https://user:pass@final.douyinvod.com/clip',
            'https://@final.douyinvod.com/clip',
            'https://:@final.douyinvod.com/clip',
            'https://final.douyinvod.com:444/clip', 'https://final.douyinvod.com/clip#fragment',
            'https://final..douyinvod.com/clip', 'https://final.douyinvod.com./clip',
            'https://' + 'x' * 64 + '.douyinvod.com/clip',
            'https://final.douyinvod.com/' + chr(92) + SECRET,
            'https://final.douyinvod.com/clip ' + SECRET,
            'https://final.douyinvod.com/clip' + chr(9) + SECRET]
        for location in locations:
            with self.subTest(location=location):
                self.setUp()
                def handler(request):
                    return httpx.Response(200, text=html(self.data)) if request.url.host == 'music.douyin.com' else httpx.Response(302, headers={'location': location})
                with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$') as caught:
                    self.fetch(handler)
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.decoder_calls, [])

    def test_invalid_redirect_url_error_is_redacted(self):
        original_url = httpx.URL
        def bounded_url(value, *args, **kwargs):
            if value == 'https://final.douyinvod.com/clip':
                raise httpx.InvalidURL(SECRET)
            return original_url(value, *args, **kwargs)
        def handler(request):
            return httpx.Response(200, text=html(self.data)) if request.url.host == 'music.douyin.com' else httpx.Response(302, headers={
                'location': 'https://final.douyinvod.com/clip'})
        with patch.object(preview.httpx, 'URL', side_effect=bounded_url):
            with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$') as caught:
                self.fetch(handler)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.decoder_calls, [])

    def test_missing_or_duplicate_media_location_is_rejected(self):
        for headers in ({}, [('location', 'https://first.douyinvod.com/clip'),
                              ('location', 'https://second.douyinvod.com/clip')]):
            with self.subTest(headers=headers):
                self.setUp()
                def handler(request):
                    return httpx.Response(200, text=html(self.data)) if request.url.host == 'music.douyin.com' else httpx.Response(302, headers=headers)
                with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$'):
                    self.fetch(handler)
                self.assertEqual(len(self.requests), 2)

    def test_redirect_loop_is_rejected_before_second_same_request(self):
        def handler(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data))
            return httpx.Response(302, headers={'location': str(request.url)})
        with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$'):
            self.fetch(handler)
        self.assertEqual(len(self.requests), 2)

    def test_redirect_loop_normalizes_host_case_and_default_port(self):
        def handler(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data))
            return httpx.Response(302, headers={'location':
                'https://SAMPLE.DOUYINVOD.COM:443/clip?signature=' + SECRET})
        with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$'):
            self.fetch(handler)
        self.assertEqual(len(self.requests), 2)

    def test_media_third_redirect_is_not_followed(self):
        streams = []
        def handler(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data))
            stream = Chunks([SECRET.encode()])
            streams.append(stream)
            return httpx.Response(302, stream=stream, headers={
                'location': 'https://next.douyinvod.com/hop-' + str(len(streams))})
        with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$'):
            self.fetch(handler)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(len(streams), 3)
        self.assertTrue(all(stream.closed and stream.reads == 0 for stream in streams))
        self.assertEqual(self.decoder_calls, [])

    def test_freshness_deadline_is_shared_across_media_redirects(self):
        now = [100.0]
        def handler(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data))
            if request.url.host == 'sample.douyinvod.com':
                now[0] = 140.0
                return httpx.Response(302, headers={'location': 'https://second.douyinvod.com/clip'})
            now[0] = 160.01
            return httpx.Response(302, headers={'location': 'https://third.douyinvod.com/clip'})
        with patch.object(preview.time, 'monotonic', side_effect=lambda: now[0]):
            with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$'):
                self.fetch(handler)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.decoder_calls, [])

    def test_redirect_final_asset_keeps_declared_and_decoded_size_limits(self):
        responses = [
            lambda: httpx.Response(200, content=b'x', headers={'content-length': str(preview.MAX_MEDIA_BYTES + 1)}),
            lambda: httpx.Response(200, stream=Chunks([b'x' * 65536] * 258)),
            lambda: httpx.Response(200, content=gzip.compress(b'x' * (preview.MAX_MEDIA_BYTES + 1)), headers={'content-encoding': 'gzip'}),
        ]
        for response in responses:
            with self.subTest(case=response):
                self.setUp()
                def handler(request):
                    if request.url.host == 'music.douyin.com':
                        return httpx.Response(200, text=html(self.data))
                    if request.url.host == 'sample.douyinvod.com':
                        return httpx.Response(302, headers={'location': 'https://final.douyinvod.com/clip'})
                    return response()
                with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$'):
                    self.fetch(handler)
                self.assertEqual(len(self.requests), 3)
                self.assertEqual(self.decoder_calls, [])

    def test_redirect_does_not_relax_full_asset_decode_rejection(self):
        full_asset = generated_mp4(seconds=8)
        def handler(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data))
            if request.url.host == 'sample.douyinvod.com':
                return httpx.Response(302, headers={'location': 'https://final.douyinvod.com/clip'})
            return httpx.Response(200, content=full_asset)
        with self.assertRaisesRegex(ValueError, '^public_preview_decode_failed$'):
            self.fetch(handler, decoder=None)

    def test_slow_page_is_not_reused_after_freshness_window(self):
        now = [100.0]
        def handler(request):
            now[0] = 160.01
            return httpx.Response(200, text=html(self.data))
        with patch.object(preview.time, 'monotonic', side_effect=lambda: now[0]):
            self.unavailable(handler=handler)

    def test_media_exceeding_freshness_window_does_not_decode(self):
        now = [100.0]
        def handler(request):
            if request.url.host == 'music.douyin.com':
                return httpx.Response(200, text=html(self.data))
            now[0] = 160.01
            return httpx.Response(200, content=b'synthetic-media')
        with patch.object(preview.time, 'monotonic', side_effect=lambda: now[0]):
            with self.assertRaisesRegex(ValueError, '^public_preview_download_failed$'):
                self.fetch(handler)
        self.assertEqual(self.decoder_calls, [])

    def test_decoder_errors_are_redacted_and_not_retried(self):
        def broken(*args):
            raise RuntimeError(SECRET)
        with self.assertRaisesRegex(ValueError, '^public_preview_decode_failed$') as caught:
            self.fetch(decoder=broken)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(len(self.requests), 2)

    def test_unconfirmed_pcm_shape_silence_duration_is_rejected(self):
        for pcm in (b'', bytearray(self.pcm), self.pcm[:-1], self.pcm[:100],
                    bytes(len(self.pcm)), self.pcm + b'\x01\x00\x02\x00'):
            with self.subTest(length=len(pcm)):
                self.setUp()
                with self.assertRaisesRegex(ValueError, '^public_preview_decode_unconfirmed$'):
                    self.fetch(decoder=lambda *_: pcm)

    def test_generated_mp4_decodes_real_cropped_preview_in_memory(self):
        media = generated_mp4()
        def handler(request):
            return httpx.Response(200, text=html(self.data)) if request.url.host == 'music.douyin.com' else httpx.Response(200, content=media)
        result = self.fetch(handler, decoder=None)
        self.assertEqual(result['duration_seconds'], 5.0)
        self.assertEqual(len(result['pcm']), 5 * preview.PCM_BYTES_PER_SECOND)
        self.assertTrue(any(result['pcm']))
        self.assertEqual(result['duration_ms'], 30000)

    def test_actual_clip_duration_is_not_padded_to_page_rounding(self):
        self.audio['previewEnd'] = 15.001
        self.audio['offsetDuration'] = 5.001
        media = generated_mp4()
        def handler(request):
            return httpx.Response(200, text=html(self.data)) if request.url.host == 'music.douyin.com' else httpx.Response(200, content=media)
        result = self.fetch(handler, decoder=None)
        self.assertEqual(result['duration_seconds'], 5.0)

    def test_full_song_asset_is_rejected_before_frame_decode(self):
        with self.assertRaisesRegex(ValueError, '^public_preview_decode_failed$'):
            preview._decode(generated_mp4(seconds=8), 5)

    def test_nonzero_origin_asset_is_rejected(self):
        with self.assertRaisesRegex(ValueError, '^public_preview_decode_failed$'):
            preview._decode(generated_mp4(start_seconds=2), 5)

    def test_missing_decoder_uses_fixed_error_code(self):
        with patch.dict(sys.modules, {'av': None}):
            with self.assertRaisesRegex(ValueError, '^public_preview_decoder_unavailable$'):
                self.fetch(decoder=None)

    def test_real_silence_does_not_confirm_media(self):
        data = generated_mp4(silent=True)
        def handler(request):
            return httpx.Response(200, text=html(self.data)) if request.url.host == 'music.douyin.com' else httpx.Response(200, content=data)
        with self.assertRaisesRegex(ValueError, '^public_preview_decode_unconfirmed$'):
            self.fetch(handler, decoder=None)

    def test_decoder_resamples_to_required_stereo_44100(self):
        pcm = preview._decode(generated_mp4(rate=48000, layout='mono'), 5)
        self.assertEqual(len(pcm), 5 * preview.PCM_BYTES_PER_SECOND)
        self.assertTrue(any(pcm))

    def test_non_mp4_and_corrupt_assets_fail_safely(self):
        for data in (b'not-an-mp4-' + SECRET.encode(), b'', b'RIFF' + b'\x00' * 100):
            with self.subTest(size=len(data)), self.assertRaisesRegex(ValueError, '^public_preview_decode_failed$') as caught:
                preview._decode(data, 5)
            self.assertNotIn(SECRET, str(caught.exception))


if __name__ == '__main__':
    unittest.main()
