"""Fresh, measured external-player events with private account context.

Only authentication binding is read from the local capture. Original events,
session IDs, timestamps, hardware/SDK/risk claims are never replayed. A log
receipt acknowledges collection and cannot prove 11003 task credit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import math
import os
import re
import threading
import time
import uuid

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import qishui, qishui_log_decode as log_decode
from .qishui_listening_media import _capture_members, _request_head

LOG_HOST = 'log5-lq.qishui.com'
LOG_PATH = '/service/2/app_log/'
_TZ = timezone(timedelta(hours=8))
_AUTH_HEADERS = frozenset(('cookie', 'x-tt-token', 'x-ss-cookie',
                           'x-tt-token-supplement', 'x-ss-dp', 'aid'))


@dataclass(repr=False)
class _Context:
    headers: dict = field(repr=False)
    identity: dict = field(repr=False)
    user_id: int = field(repr=False)
    sessions: dict = field(default_factory=dict, repr=False)
    attempts: set = field(default_factory=set, repr=False)
    lock: object = field(default_factory=threading.Lock, repr=False)


def _identity(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('header'), dict):
        return None
    header = payload['header']
    if str(header.get('aid')) != '8478' or header.get('app_name') != 'luna':
        return None
    identity = {'aid': header['aid'], 'app_name': 'luna'}
    for key in ('device_id', 'install_id', 'cdid'):
        value = header.get(key)
        if type(value) not in (str, int) or not 1 <= len(str(value)) <= 256 or not re.fullmatch(r'[A-Za-z0-9_-]+', str(value)):
            return None
        identity[key] = value
    custom = header.get('custom')
    openid = custom.get('openid') if isinstance(custom, dict) else None
    if type(openid) not in (str, int) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', str(openid)):
        return None
    identity['custom'] = {'openid': openid, 'user_login_status': 1}
    events = payload.get('event_v3')
    if not isinstance(events, list) or not 1 <= len(events) <= log_decode.MAX_EVENTS:
        return None
    users = {e['user_id'] for e in events if isinstance(e, dict) and type(e.get('user_id')) is int and 0 < e['user_id'] < 10 ** 32}
    if len(users) != 1:
        return None
    user = next(iter(users))
    if any(type(e.get('uid')) is int and e['uid'] > 0 and e['uid'] != user for e in events if isinstance(e, dict)):
        return None
    return identity, user


def load_context(capture_path, api_service):
    """Read same-token fixed-host authentication, never return old events."""
    headers = api_service.get('headers') if isinstance(api_service, dict) else None
    token = headers.get('x-tt-token') if isinstance(headers, dict) else None
    if (not isinstance(api_service, dict) or api_service.get('host') != qishui.API_HOST
            or not isinstance(token, str) or not token):
        raise ValueError('listening_log_context_invalid')
    selected = None
    for raw in _capture_members(capture_path):
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeError:
            continue
        url, headers = _request_head(text)
        if (url is None or url.hostname != LOG_HOST or url.path != LOG_PATH
                or headers.get('x-tt-token') != token):
            continue
        at = text.find(log_decode._PREFIX.decode('latin1'))
        length = headers.get('content-length', '')
        if at < 0 or not length.isdecimal() or not 1 <= int(length) <= log_decode.MAX_ENCRYPTED_BYTES:
            continue
        try:
            body = text[at:at + int(length)].encode('latin1')
            if len(body) != int(length):
                continue
            payload, _, _ = log_decode._decoded_json(body)
        except (ValueError, UnicodeError, RecursionError):
            continue
        account = _identity(payload)
        if account is not None:
            identity, user = account
            selected = _Context({key: headers[key] for key in _AUTH_HEADERS if headers.get(key)}, identity, user)
    if selected is None:
        raise ValueError('matching_log_session_unavailable')
    return selected


def _encode(events, identity):
    key, iv = uuid.uuid4().hex, uuid.uuid4().hex[:16]
    payload = {'magic_tag': 'ss_app_log', 'local_time': time.time(), 'uid_enable': 1,
               'priority_enable': 1, 'key': key, 'iv': iv,
               'header': {**identity, 'device_platform': 'windows', 'os': 'Windows',
                          'request_from': 'external_measured_player', 'display_name': 'MultiPlatformToolkit'},
               'event_v3': events}
    plain = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    compressed = gzip.compress(plain, mtime=0)
    clear = hashlib.sha512(compressed).digest() + compressed
    padding = 16 - len(clear) % 16
    seed = os.urandom(32)
    material = hashlib.sha512(hashlib.sha512(seed).digest() + log_decode._FORMAT_CONST).digest()
    encryptor = Cipher(algorithms.AES(material[:16]), modes.CBC(material[16:32])).encryptor()
    return log_decode._PREFIX + seed + encryptor.update(clear + bytes((padding,)) * padding) + encryptor.finalize()


def _send(context, events, *, transport=None):
    raw = _encode(events, context.identity)
    headers = {**context.headers, 'user-agent': 'MultiPlatformToolkit/1.0 (Windows; measured-audio)',
               'content-type': 'application/octet-stream;tt-data=a',
               'x-ss-stub': hashlib.md5(raw).hexdigest().upper()}
    params = {key: context.identity[key] for key in ('aid', 'app_name', 'device_id', 'cdid')}
    params.update(iid=context.identity['install_id'], device_platform='windows')
    result = {'http_status': None, 'accepted': False, 'task_credit_verified': False, 'error': ''}
    try:
        # Fixed host, isolated headers, no redirect or transport-level retry.
        with httpx.Client(timeout=httpx.Timeout(20, connect=8), follow_redirects=False,
                          transport=transport, trust_env=False) as client:
            with client.stream('POST', 'https://' + LOG_HOST + LOG_PATH, params=params,
                               headers=headers, content=raw) as response:
                result['http_status'] = response.status_code
                body = bytearray()
                for chunk in response.iter_bytes(65536):
                    body.extend(chunk)
                    if len(body) > log_decode.MAX_ENCRYPTED_BYTES:
                        result['error'] = 'response_limit'
                        return result
                if response.status_code != 200:
                    result['error'] = 'http_unconfirmed'
                    return result
        receipt = log_decode.summarize_app_log_response(raw, bytes(body))
        result['accepted'] = receipt['accepted']
        result['error'] = receipt['error']
        for key in ('user_is_auth', 'user_is_login'):
            if key in receipt:
                result[key] = receipt[key]
        return result
    except (httpx.HTTPError, ValueError, OSError):
        result['error'] = 'transport_unconfirmed'
        return result


def _validated(context, track_id, artist_id, anchor_uid, session_id, started_at, duration_ms, is_preview):
    if not isinstance(context, _Context):
        raise ValueError('listening_log_context_invalid')
    ids = tuple(qishui._id(value) for value in (track_id, artist_id, anchor_uid))
    if not all(ids) or any(type(value) is not str for value in (track_id, artist_id, anchor_uid)):
        raise ValueError('listening_log_parameters_invalid')
    try:
        if type(session_id) is not str or str(uuid.UUID(session_id)) != session_id:
            raise ValueError
    except (ValueError, AttributeError):
        raise ValueError('listening_log_parameters_invalid') from None
    if (type(started_at) not in (int, float) or not math.isfinite(started_at) or started_at <= 0
            or type(duration_ms) is not int or not 5000 <= duration_ms <= 600000
            or type(is_preview) is not bool):
        raise ValueError('listening_log_parameters_invalid')
    return ids


def _event(context, name, stamp, session_id, params):
    return {'event': name, 'user_is_login': 1, 'user_id': context.user_id, 'uid': context.user_id,
            'session_id': session_id, 'local_time_ms': int(stamp * 1000),
            'datetime': datetime.fromtimestamp(stamp, _TZ).strftime('%Y-%m-%d %H:%M:%S'), 'params': params}


def _common(track_id, session_id, duration_ms, is_preview):
    return {'group_id': track_id, 'group_type': 'track', 'media_type': 'track',
            'scene_name': 'fansclub_page', 'queue_type': 'chart', 'is_preview': int(is_preview),
            'video_model_type': 'preview' if is_preview else 'full', 'total_duration': duration_ms,
            'player_source': 'external_measured_player', 'play_session_id': session_id, 'volume': 0.0}


def send_start(context, *, track_id, artist_id, anchor_uid, session_id, started_at,
               duration_ms, is_preview, transport=None):
    """Send one fresh start, called only after verified muted playback starts."""
    _validated(context, track_id, artist_id, anchor_uid, session_id, started_at, duration_ms, is_preview)
    if abs(time.time() - started_at) > 30:
        raise ValueError('listening_start_not_current')
    values = (track_id, artist_id, anchor_uid, started_at, duration_ms, is_preview)
    with context.lock:
        if session_id in context.sessions:
            raise ValueError('listening_start_already_attempted')
        context.sessions[session_id] = values
        context.attempts.add((session_id, 'start'))
    common = _common(track_id, session_id, duration_ms, is_preview)
    events = [_event(context, 'audio_play', started_at, session_id, {**common, 'is_playing': 1}),
              _event(context, 'audio_play_start', started_at, session_id, {**common, 'is_success': 1})]
    return _send(context, events, transport=transport)


def send_finish(context, *, track_id, artist_id, anchor_uid, session_id, started_at,
                ended_at, measured_seconds, duration_ms, is_preview, transport=None):
    """Report only a completed, device-measured segment; never synthesize time."""
    _validated(context, track_id, artist_id, anchor_uid, session_id, started_at, duration_ms, is_preview)
    if (type(ended_at) not in (int, float) or not math.isfinite(ended_at)
            or type(measured_seconds) not in (int, float) or not math.isfinite(measured_seconds)
            or not 0 < measured_seconds <= duration_ms / 1000
            or not measured_seconds <= ended_at - started_at <= 610
            or abs(time.time() - ended_at) > 30):
        raise ValueError('listening_measurement_unconfirmed')
    values = (track_id, artist_id, anchor_uid, started_at, duration_ms, is_preview)
    with context.lock:
        if context.sessions.get(session_id) != values:
            raise ValueError('listening_start_unmatched')
        if (session_id, 'finish') in context.attempts:
            raise ValueError('listening_finish_already_attempted')
        context.attempts.add((session_id, 'finish'))
    measured = int(measured_seconds * 1000)
    common = _common(track_id, session_id, duration_ms, is_preview)
    # These field roles follow the service's observed schema, not their names.
    params = {**common, 'duration': measured, 'duration_v2': measured, 'group_duration': measured,
              'artist_id': anchor_uid, 'author_id': anchor_uid, 'anchor_id': artist_id,
              'audio_finish_status': 'finished'}
    events = [_event(context, 'audio_over', ended_at, session_id, {**params, 'audio_over_status': 'finished'}),
              _event(context, 'audio_finish', ended_at, session_id, params),
              _event(context, 'audio_play_end', ended_at, session_id, {**common, 'play_duration': measured,
                      'has_seek': 0, 'is_play_success': 1, 'finish_reason': 'finished'})]
    return _send(context, events, transport=transport)
