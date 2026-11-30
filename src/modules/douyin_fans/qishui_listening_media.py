"""Private, bounded preparation of authorized Qishui media.

This adapter never starts playback or reports listening. Captured media is
usable only with the same current API token and an unexpired official model.
An explicit caller option also permits fresh official anonymous previews,
without treating them as account-specific full-track authorization. URLs,
content keys and decoded PCM are private in-memory execution material.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import io
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import zipfile

import httpx

from . import qishui, qishui_capture

MAX_MEDIA_BYTES = 16 * 1024 * 1024
MAX_AUDIO_SECONDS = 600
PCM_BYTES_PER_SECOND = 44100 * 2 * 2
_SHANGHAI = timezone(timedelta(hours=8))


def _capture_members(path):
    """Yield bounded bytes without extracting members or trusting their names."""
    try:
        with zipfile.ZipFile(Path(path)) as bundle:
            members = bundle.infolist()
            if len(members) > qishui_capture.MAX_MEMBERS:
                raise ValueError
            total = 0
            for member in members:
                if member.is_dir() or not member.filename.lower().endswith('.txt'):
                    continue
                total += member.file_size
                if (member.flag_bits & 1 or member.file_size > qishui_capture.MAX_RECORD_BYTES
                        or total > qishui_capture.MAX_TOTAL_BYTES
                        or member.file_size > max(1, member.compress_size) * qishui_capture.MAX_COMPRESSION_RATIO):
                    raise ValueError
                with bundle.open(member) as stream:
                    raw = stream.read(qishui_capture.MAX_RECORD_BYTES + 1)
                if len(raw) != member.file_size or len(raw) > qishui_capture.MAX_RECORD_BYTES:
                    raise ValueError
                yield raw
    except (OSError, ValueError, TypeError, RuntimeError, zipfile.BadZipFile, NotImplementedError):
        raise ValueError('listening_capture_unavailable') from None


def _request_head(text):
    """Read only the first request's headers; reject duplicate header names."""
    lines = text.splitlines()
    at = next((i for i, line in enumerate(lines) if qishui_capture._REQUEST.fullmatch(line)), None)
    if at is None:
        return None, {}
    match = qishui_capture._REQUEST.fullmatch(lines[at])
    try:
        url = urlsplit(match.group(2))
        if url.scheme != 'https' or url.username or url.password or url.port not in (None, 443):
            return None, {}
    except ValueError:
        return None, {}
    headers = {}
    for line in lines[at + 1:]:
        if not line.strip():
            break
        key, separator, value = line.partition(':')
        key = key.strip().lower()
        if not separator or not re.fullmatch(r'[a-z0-9-]{1,128}', key) or key in headers:
            return None, {}
        value = value.strip()
        if len(value) > 32768 or not value.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in value):
            return None, {}
        headers[key] = value
    return url, headers


def _number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def _walk(value, *, depth=0):
    if depth > 48:
        raise ValueError('authorized_media_unavailable')
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child, depth=depth + 1)


def _model(track, artist_id, now):
    artists = track.get('artists')
    if not isinstance(artists, list) or artist_id not in [qishui._id(a.get('id')) for a in artists if isinstance(a, dict)]:
        return None
    player = track.get('player_info')
    labels = track.get('label_info') or {}
    if not isinstance(player, dict) or not isinstance(labels, dict):
        return None
    if 'only_vip_playable' in labels and type(labels['only_vip_playable']) is not bool:
        return None
    model_type = player.get('video_model_type')
    if type(model_type) is not int or model_type not in (1, 2):
        return None
    if model_type == 1 and (labels.get('only_vip_playable') is True or track.get('preview') or track.get('audition_info')):
        return None
    expiry = _number(player.get('expire_at'))
    raw = player.get('video_model')
    if expiry is None or expiry <= now or not isinstance(raw, str) or len(raw) > 1024 * 1024:
        return None
    try:
        model = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(model, dict):
        return None
    expiry = _number(model.get('url_expire'))
    duration = _number(model.get('video_duration'))
    if (expiry is None or expiry <= now or duration is None or not 5 <= duration < MAX_AUDIO_SECONDS
            or model_type == 2 and duration > 90):
        return None
    entries = model.get('video_list')
    if not isinstance(entries, list) or not entries or len(entries) > 32 or not isinstance(entries[0], dict):
        return None
    duration_ms = track.get('duration')
    if type(duration_ms) is not int or not 5000 <= duration_ms <= MAX_AUDIO_SECONDS * 1000:
        return None
    if duration * 1000 > duration_ms + 1000:
        return None
    return entries[0], duration, duration_ms, model_type == 2


def _media_url(entry):
    raw = entry.get('main_url')
    if not isinstance(raw, str) or not 1 <= len(raw) <= 32768:
        raise ValueError('authorized_media_unavailable')
    try:
        url = raw if raw.startswith('https://') else base64.b64decode(raw, validate=True).decode('ascii')
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.hostname or not parsed.hostname.endswith('.douyinvod.com')
                or parsed.username or parsed.password or parsed.port not in (None, 443) or parsed.fragment
                or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
            raise ValueError
        return url
    except (ValueError, UnicodeError):
        raise ValueError('authorized_media_unavailable') from None


def _content_key(entry):
    try:
        value = entry['encrypt_info']['spade_a']
        if not isinstance(value, str) or len(value) > 4096:
            raise ValueError
        raw = base64.b64decode(value, validate=True)
        if not 4 <= len(raw) <= 2048:
            raise ValueError
        padding = (raw[0] ^ raw[1] ^ raw[2]) - 48
        if not 0 <= padding <= len(raw) - 3:
            raise ValueError
        inner = raw[1:len(raw) - padding]
        previous = b'\xfa\x55' + inner
        result = bytearray()
        for index, item in enumerate(inner):
            item = (item ^ previous[index]) - index.bit_count() - 21
            while item < 0:
                item += 255
            result.append(item % 256)
        skip = int(chr(result[0]), 36)
        key = result[1:1 + len(raw) - padding - 2 - skip].decode('ascii').strip()
        if not re.fullmatch(r'[a-fA-F0-9]{32}', key):
            raise ValueError
        return key
    except (KeyError, TypeError, ValueError, IndexError, UnicodeError):
        raise ValueError('authorized_media_unavailable') from None


def inspect_capture_authorization(capture_path, api_service, artist_id, *, now=None):
    """Inspect model availability locally, without preparing or playing media.

    Historical server time is used only to distinguish an expired, formerly
    eligible model from an unknown or malformed one. It is never passed to
    preparation, downloading or playback, and no authorization material leaves
    this function. Counts describe distinct target-artist tracks, not durations
    listened or fan-task completion.
    """
    result = {'status': 'unavailable', 'checked_at': None,
              'valid_full_track_count': 0, 'valid_preview_track_count': 0,
              'expired_track_count': 0, 'latest_expiry_at': None}
    try:
        stamp = time.time() if now is None else _number(now)
        if stamp is None:
            return result
        result['checked_at'] = datetime.fromtimestamp(stamp, _SHANGHAI).isoformat(timespec='seconds')
    except (ValueError, TypeError, OverflowError, OSError):
        return result
    artist_id = qishui._id(artist_id)
    headers = api_service.get('headers') if isinstance(api_service, dict) else None
    token = headers.get('x-tt-token') if isinstance(headers, dict) else None
    if (not artist_id or not isinstance(api_service, dict)
            or api_service.get('host') != qishui.API_HOST
            or not isinstance(token, str) or not token):
        return result
    full, preview, expired, deadlines = set(), set(), set(), []
    try:
        for raw in _capture_members(capture_path):
            try:
                text = raw.decode('utf-8-sig')
            except UnicodeError:
                continue
            url, captured_headers = _request_head(text)
            if (url is None or url.hostname != qishui.API_HOST
                    or captured_headers.get('x-tt-token') != token):
                continue
            record = qishui_capture._record(raw, 0)
            if (not record or record.get('status') != 200
                    or not qishui_capture._business_ok(record.get('response'))):
                continue
            observed = qishui_capture._time(record)[3]
            for track in _walk(record['response']):
                track_id = qishui._id(track.get('id'))
                if not track_id:
                    continue
                candidate = _model(track, artist_id, stamp)
                current = candidate is not None
                if not current:
                    if not math.isfinite(observed) or observed > stamp:
                        continue
                    candidate = _model(track, artist_id, observed)
                if candidate is None:
                    continue
                # Reject malformed private material without fetching it. A
                # structurally valid wrapper alone is not a usable model.
                entry, _, _, is_preview = candidate
                try:
                    _media_url(entry)
                    _content_key(entry)
                    player = track['player_info']
                    model = json.loads(player['video_model'])
                    deadline = min(_number(player['expire_at']), _number(model['url_expire']))
                    datetime.fromtimestamp(deadline, _SHANGHAI)
                except (ValueError, TypeError, KeyError, OverflowError, OSError):
                    continue
                deadlines.append(deadline)
                if current:
                    (preview if is_preview else full).add(track_id)
                else:
                    expired.add(track_id)
    except (ValueError, TypeError, OverflowError, OSError, UnicodeError, RecursionError):
        # Never publish a partial scan as an authoritative availability count
        # after an archive, size or structural bound has failed.
        return result
    preview -= full
    expired -= full | preview
    result.update(status='available' if full or preview else 'expired' if expired else 'unavailable',
                  valid_full_track_count=len(full), valid_preview_track_count=len(preview),
                  expired_track_count=len(expired),
                  latest_expiry_at=datetime.fromtimestamp(max(deadlines), _SHANGHAI).isoformat(timespec='seconds')
                  if deadlines else None)
    return result


def _download(url, *, transport=None):
    output = bytearray()
    try:
        # An isolated client has no API cookie jar or account headers.
        with httpx.Client(timeout=httpx.Timeout(20, connect=8), follow_redirects=False,
                          transport=transport, trust_env=False) as client:
            with client.stream('GET', url) as response:
                if response.status_code != 200:
                    raise ValueError
                size = response.headers.get('content-length')
                if size is not None and (not size.isdecimal() or int(size) > MAX_MEDIA_BYTES):
                    raise ValueError
                for chunk in response.iter_bytes(65536):
                    output.extend(chunk)
                    if len(output) > MAX_MEDIA_BYTES:
                        raise ValueError
        if not output:
            raise ValueError
        return bytes(output)
    except (httpx.HTTPError, ValueError, OSError):
        raise ValueError('authorized_media_download_failed') from None


def _decode(data, key, expected_seconds):
    try:
        import av
    except ImportError:
        raise ValueError('listening_decoder_unavailable') from None
    output = bytearray()
    try:
        # Decode only an in-memory MP4. External movie references stay disabled.
        with av.open(io.BytesIO(data), mode='r', format='mov', options={
                'decryption_key': key, 'enable_drefs': '0', 'use_absolute_path': '0'}) as container:
            streams = list(container.streams.audio)
            if len(streams) != 1:
                raise ValueError
            resampler = av.AudioResampler(format='s16', layout='stereo', rate=44100)
            for frame in container.decode(streams[0]):
                for converted in resampler.resample(frame):
                    output.extend(bytes(converted.planes[0])[:converted.samples * 4])
                    if len(output) > int((expected_seconds + 1) * PCM_BYTES_PER_SECOND):
                        raise ValueError
            for converted in resampler.resample(None):
                output.extend(bytes(converted.planes[0])[:converted.samples * 4])
        # AAC containers can decode trailing encoder padding. Keep only the
        # officially authorized interval; never extend it with silence.
        return bytes(output[:int(round(expected_seconds * 44100)) * 4])
    except Exception:
        raise ValueError('authorized_media_decode_failed') from None


def prepare_media(capture_path, api_service, artist_id, track_id, *, anchor_uid=None,
                  now=None, transport=None, decoder=None, allow_public_preview=False):
    """Return private PCM plus metadata; never persist or expose it in a snapshot.

    ``duration_seconds`` describes the authorized PCM, while ``duration_ms`` is
    catalogue metadata for total_duration events and is never elapsed listening.
    ``decoder`` is an injectable in-memory decoder for synthetic offline tests.
    """
    artist_id, track_id = qishui._id(artist_id), qishui._id(track_id)
    headers = api_service.get('headers') if isinstance(api_service, dict) else None
    token = headers.get('x-tt-token') if isinstance(headers, dict) else None
    if (not artist_id or not track_id or not isinstance(api_service, dict)
            or api_service.get('host') != qishui.API_HOST or not isinstance(token, str) or not token):
        raise ValueError('listening_media_context_invalid')
    stamp = time.time() if now is None else _number(now)
    if stamp is None:
        raise ValueError('listening_media_context_invalid')
    try:
        content = qishui.fetch_content_with_fallback(artist_id, api_service, track_id=track_id,
            anchor_uid=anchor_uid, transport=transport)
    except Exception:
        raise ValueError('listening_media_target_unverified') from None
    if not isinstance(content, dict):
        raise ValueError('listening_media_target_unverified')
    artist, tracks = content.get('artist'), content.get('tracks')
    if not isinstance(artist, dict) or not isinstance(tracks, list):
        raise ValueError('listening_media_target_unverified')
    if (artist.get('id') != artist_id or anchor_uid is not None and artist.get('anchor_uid') != anchor_uid
            or not any(isinstance(t, dict) and t.get('id') == track_id and artist_id in t.get('artist_ids', [])
                       for t in tracks)):
        raise ValueError('listening_media_target_unverified')
    selected = None
    for raw in _capture_members(capture_path):
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeError:
            continue
        url, headers = _request_head(text)
        if url is None or url.hostname != qishui.API_HOST or headers.get('x-tt-token') != token:
            continue
        record = qishui_capture._record(raw, 0)
        if not record or record.get('status') != 200 or not qishui_capture._business_ok(record.get('response')):
            continue
        for track in _walk(record['response']):
            if qishui._id(track.get('id')) == track_id:
                candidate = _model(track, artist_id, stamp)
                if candidate is not None:
                    selected = candidate
    if selected is None:
        if allow_public_preview is True:
            # The native target and account context were checked above. This
            # isolated provider obtains its own fresh public preview permission;
            # no captured URL, expired model, token or account header is passed.
            from .qishui_public_preview import prepare_preview
            return prepare_preview(artist_id, track_id, transport=transport)
        raise ValueError('authorized_media_unavailable')
    entry, expected, duration_ms, preview = selected
    url, key = _media_url(entry), _content_key(entry)
    encoded = _download(url, transport=transport)
    try:
        pcm = (decoder or _decode)(encoded, key, expected)
    except Exception:
        raise ValueError('authorized_media_decode_failed') from None
    if (type(pcm) is not bytes or not pcm or len(pcm) % 4
            or len(pcm) > MAX_AUDIO_SECONDS * PCM_BYTES_PER_SECOND
            or abs(len(pcm) / PCM_BYTES_PER_SECOND - expected) > 0.25 or not any(pcm)):
        raise ValueError('authorized_media_decode_unconfirmed')
    return {'pcm': pcm, 'duration_seconds': len(pcm) / PCM_BYTES_PER_SECOND,
            'duration_ms': duration_ms, 'is_preview': preview}
