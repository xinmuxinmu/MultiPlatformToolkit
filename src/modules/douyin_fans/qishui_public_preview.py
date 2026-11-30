"""Fresh anonymous official previews, kept separate from account permissions.

The official page authorizes only its explicit preview interval. Its media must
already be a matching, origin-zero clip; full-track assets are never decoded.
No native session, page data, media URL or audio is cached or written to disk.
"""
from __future__ import annotations

import io
import math
import re
import time
from urllib.parse import urlsplit

import httpx

from . import qishui, qishui_public_content as public

MAX_MEDIA_BYTES = 16 * 1024 * 1024
MAX_FRESH_SECONDS = 60
MAX_MEDIA_REDIRECTS = 2
MAX_CATALOGUE_SECONDS = 600
PREVIEW_TOLERANCE = 0.25
SAMPLE_RATE = 44100
PCM_BYTES_PER_SECOND = SAMPLE_RATE * 2 * 2


def _number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def _fresh(started):
    elapsed = time.monotonic() - started
    if not math.isfinite(elapsed) or not 0 <= elapsed <= MAX_FRESH_SECONDS:
        raise ValueError('public_preview_unavailable')


def _media_url(url):
    """Validate an absolute CDN location without resolving or following it."""
    if (not isinstance(url, str) or not 1 <= len(url) <= 32768
            or not url.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in url)
            or '\\' in url):
        raise ValueError
    parsed = urlsplit(url)
    host = parsed.hostname or ''
    if (parsed.scheme != 'https' or not host.endswith('.douyinvod.com')
            or len(host) > 253 or any(len(label) > 63 for label in host.split('.'))
            or not re.fullmatch(r'[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)*', host)
            or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.fragment):
        raise ValueError
    return url


def _read(url, *, accept, maximum, started, transport, params=None, page=False):
    code = 'public_preview_unavailable' if page else 'public_preview_download_failed'
    try:
        seen = set()
        for hop in range(1 if page else MAX_MEDIA_REDIRECTS + 1):
            _fresh(started)
            if not page:
                url = _media_url(url)
            canonical = str(httpx.URL(url))
            if canonical in seen:
                raise ValueError
            seen.add(canonical)
            # Every hop gets a separate client. Response cookies, API headers,
            # environment auth, and previous-host context are never inherited.
            with httpx.Client(headers={'user-agent': public.USER_AGENT, 'accept': accept},
                              timeout=httpx.Timeout(18, connect=8), follow_redirects=False,
                              trust_env=False, transport=transport) as client:
                with client.stream('GET', url, params=params) as response:
                    _fresh(started)
                    if response.is_redirect:
                        if (page or response.status_code not in (301, 302, 303, 307, 308)
                                or hop >= MAX_MEDIA_REDIRECTS):
                            raise ValueError
                        locations = response.headers.get_list('location')
                        if len(locations) != 1:
                            raise ValueError
                        url = _media_url(locations[0])
                        # Redirect response bodies are not consumed. The next
                        # absolute CDN URL is independently checked at the next
                        # iteration, under the original freshness deadline.
                        continue
                    if response.status_code != 200:
                        raise ValueError
                    declared = response.headers.get('content-length')
                    if declared is not None and (not declared.isdecimal() or int(declared) > maximum):
                        raise ValueError
                    output = bytearray()
                    for chunk in response.iter_bytes(chunk_size=65536):
                        _fresh(started)
                        output.extend(chunk)
                        if len(output) > maximum:
                            raise ValueError
                    _fresh(started)
                    if not output:
                        raise ValueError
                    return bytes(output)
        raise ValueError
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, OSError, OverflowError):
        raise ValueError(code) from None


def _authorization(html, artist_id, track_id):
    try:
        parser = public._InlineScripts()
        parser.feed(html)
        root = public._bootstrap(parser.finish())
        loader = root.get('loaderData')
        page = loader.get('track_page') if isinstance(loader, dict) else None
        audio = page.get('audioWithLyricsOption') if isinstance(page, dict) else None
        track = audio.get('trackInfo') if isinstance(audio, dict) else None
        if (not isinstance(track, dict)
                or any(qishui._id(value) != track_id for value in (
                    page.get('track_id'), audio.get('track_id'), track.get('id')))
                or audio.get('hasCopyright') is not True
                or type(audio.get('status_code')) is not int or audio['status_code'] != 0
                or audio.get('encrypt') is not False):
            raise ValueError
        normalized = qishui.parse_tracks({'tracks': [track]}, artist_id)
        duration_ms = track.get('duration')
        if (len(normalized) != 1 or normalized[0]['id'] != track_id
                or type(duration_ms) is not int
                or not 5000 <= duration_ms <= MAX_CATALOGUE_SECONDS * 1000):
            raise ValueError
        names = ('duration', 'previewStart', 'previewEnd', 'offsetStart', 'offsetDuration')
        values = [_number(audio.get(name)) for name in names]
        if any(value is None for value in values):
            raise ValueError
        total, start, end, offset, length = values
        expected = end - start
        if (not 5 <= expected <= 90 or not 0 <= start < end <= total
                or abs(total - duration_ms / 1000) > 0.001
                or abs(offset - start) > 0.001 or abs(length - expected) > 0.001):
            raise ValueError
        url = _media_url(audio.get('url'))
        return url, expected, duration_ms
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError,
            RecursionError, OverflowError):
        raise ValueError('public_preview_unavailable') from None


def _decode(data, expected_seconds):
    try:
        import av
    except ImportError:
        raise ValueError('public_preview_decoder_unavailable') from None
    try:
        output = bytearray()
        with av.open(io.BytesIO(data), mode='r', format='mov', options={
                'enable_drefs': '0', 'use_absolute_path': '0'}) as container:
            streams = list(container.streams.audio)
            if len(streams) != 1 or len(container.streams) != 1:
                raise ValueError
            stream = streams[0]
            if stream.duration is None or stream.time_base is None or stream.start_time != 0:
                raise ValueError
            seconds = _number(float(stream.duration * stream.time_base))
            whole_seconds = _number(container.duration / av.time_base) if container.duration is not None else None
            if (seconds is None or whole_seconds is None
                    or container.start_time not in (None, 0)
                    or abs(seconds - expected_seconds) > PREVIEW_TOLERANCE
                    or abs(whole_seconds - expected_seconds) > PREVIEW_TOLERANCE):
                # Inspect headers before decoding. A complete song with a
                # separate preview offset is not an accepted clip asset.
                raise ValueError
            resampler = av.AudioResampler(format='s16', layout='stereo', rate=SAMPLE_RATE)
            previous_end = 0.0
            saw_frame = False
            for frame in container.decode(stream):
                if frame.pts is None or frame.time_base is None or not frame.sample_rate:
                    raise ValueError
                frame_start = float(frame.pts * frame.time_base)
                if (not math.isfinite(frame_start)
                        or abs(frame_start - previous_end) > 1 / frame.sample_rate + 1e-7):
                    raise ValueError
                previous_end = frame_start + frame.samples / frame.sample_rate
                if previous_end > expected_seconds + PREVIEW_TOLERANCE:
                    raise ValueError
                saw_frame = True
                for converted in resampler.resample(frame):
                    output.extend(bytes(converted.planes[0])[:converted.samples * 4])
                    if len(output) > int((expected_seconds + PREVIEW_TOLERANCE) * PCM_BYTES_PER_SECOND):
                        raise ValueError
            for converted in resampler.resample(None):
                output.extend(bytes(converted.planes[0])[:converted.samples * 4])
                if len(output) > int((expected_seconds + PREVIEW_TOLERANCE) * PCM_BYTES_PER_SECOND):
                    raise ValueError
            if not saw_frame:
                raise ValueError
        # Encoder padding can extend the last AAC frame. Trim it, never fill
        # a short asset with silence or claim its metadata as elapsed time.
        limit = math.floor(min(expected_seconds, seconds, whole_seconds) * SAMPLE_RATE + 1e-7) * 4
        return bytes(output[:limit])
    except Exception:
        raise ValueError('public_preview_decode_failed') from None


def prepare_preview(artist_id, track_id, *, transport=None, decoder=None):
    """Prepare only this fresh page's explicit, already-cropped public preview.

    ``duration_ms`` remains full-song metadata. ``duration_seconds`` is the
    actual returned stereo PCM length and never evidence of task completion.
    The optional decoder is a private offline-test seam taking bytes/seconds.
    """
    artist_id, track_id = qishui._id(artist_id), qishui._id(track_id)
    if not artist_id or not track_id:
        raise ValueError('public_preview_unavailable')
    started = time.monotonic()
    raw = _read(public.ENDPOINT, accept='text/html', maximum=public.MAX_HTML_BYTES,
                started=started, transport=transport, params={'track_id': track_id}, page=True)
    try:
        html = raw.decode('utf-8-sig', errors='strict')
    except UnicodeError:
        raise ValueError('public_preview_unavailable') from None
    url, expected, duration_ms = _authorization(html, artist_id, track_id)
    _fresh(started)
    data = _read(url, accept='audio/mp4', maximum=MAX_MEDIA_BYTES,
                 started=started, transport=transport)
    _fresh(started)
    try:
        pcm = (decoder or _decode)(data, expected)
    except ValueError as exc:
        if decoder is None and str(exc) == 'public_preview_decoder_unavailable':
            raise ValueError('public_preview_decoder_unavailable') from None
        raise ValueError('public_preview_decode_failed') from None
    except Exception:
        raise ValueError('public_preview_decode_failed') from None
    if type(pcm) is not bytes or not pcm or len(pcm) % 4:
        raise ValueError('public_preview_decode_unconfirmed')
    actual = len(pcm) / PCM_BYTES_PER_SECOND
    maximum_pcm = math.floor(expected * SAMPLE_RATE + 1e-7) * 4
    if (actual < 5 or len(pcm) > maximum_pcm
            or expected - actual > PREVIEW_TOLERANCE or not any(pcm)):
        raise ValueError('public_preview_decode_unconfirmed')
    return {'pcm': pcm, 'duration_seconds': actual, 'duration_ms': duration_ms,
            'is_preview': True, 'source': 'official_public_preview'}
