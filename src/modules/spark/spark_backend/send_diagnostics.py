"""Bounded local receipt diagnostics containing only allowlisted identifiers and codes."""
import json
import os
import re
import threading
import uuid
from datetime import datetime

from spark_backend.config import DATA_DIR


RECEIPTS_FILE = os.path.join(DATA_DIR, 'send_receipts.jsonl')
MAX_FILE_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
_lock = threading.Lock()


def _code(statuses, source, value):
    # bool is an int subclass, and strings may contain arbitrary response data.
    if type(value) is int:
        statuses[source] = value


def _response_summary(raw):
    result = {'response_format': 'empty', 'statuses': {}}
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return result
    if len(raw) > MAX_RESPONSE_BYTES:
        result['response_format'] = 'oversized'
        return result
    statuses = result['statuses']
    if raw.lstrip()[:1] == b'{':
        result['response_format'] = 'json'
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                _code(statuses, 'json.status_code', data.get('status_code'))
        except (TypeError, ValueError, UnicodeError):
            result['response_format'] = 'invalid_json'
        return result

    # Delayed import avoids a cycle when http_im records a response.
    from spark_backend.http_im import _parse_fields

    result['response_format'] = 'protobuf'
    try:
        fields = _parse_fields(raw)
        for number, wire, value in fields:
            if number == 1 and wire == 0:
                result['cmd'] = value
            elif number == 2 and wire == 0:
                result['seq'] = value
            elif number == 3 and wire == 0:
                _code(statuses, 'envelope.status_code', value)
            elif number == 6 and wire == 2:
                for body_number, body_wire, body in _parse_fields(value):
                    if body_number != 100 or body_wire != 2:
                        continue
                    for sub_number, sub_wire, sub_value in _parse_fields(body):
                        if sub_number == 1 and sub_wire == 0 and sub_value > 0:
                            result['server_message_id'] = str(sub_value)
                        elif sub_number == 3 and sub_wire == 0:
                            _code(statuses, 'body.status', sub_value)
                        elif sub_number == 5 and sub_wire == 0:
                            _code(statuses, 'body.check_code', sub_value)
                        elif sub_number == 6 and sub_wire == 2:
                            try:
                                extra = json.loads(sub_value)
                            except (TypeError, ValueError, UnicodeError):
                                continue
                            if isinstance(extra, dict):
                                _code(statuses, 'body.extra.status_code', extra.get('status_code'))
    except (TypeError, ValueError, IndexError, UnicodeError):
        result['response_format'] = 'invalid_protobuf'
    return result


def record_send_response(raw, *, account_id, client_message_id, http_status, ok, result_code, channel='http'):
    """Append a safe receipt summary; diagnostics must never affect sending.

    Response text, unknown extra values, message content, contacts, request data,
    headers and cookies are deliberately excluded. Only locally supplied account
    IDs and UUIDs, numeric protocol codes, a known channel and an optional server
    ID are retained.
    """
    try:
        entry = {'timestamp': datetime.now().isoformat(timespec='seconds'), 'ok': ok is True}
        if type(channel) is str and channel in ('http', 'browser'):
            entry['channel'] = channel
        account = str(account_id or '')
        if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', account):
            entry['account_id'] = account
        try:
            entry['client_message_id'] = str(uuid.UUID(str(client_message_id)))
        except (ValueError, TypeError, AttributeError):
            pass
        if type(http_status) is int:
            entry['http_status'] = http_status
        if type(result_code) is int:
            entry['result_code'] = result_code
        entry.update(_response_summary(raw))
        entry['error_sources'] = [source for source, code in entry['statuses'].items() if code != 0]
        line = json.dumps(entry, ensure_ascii=False, separators=(',', ':')) + '\n'
        with _lock:
            os.makedirs(os.path.dirname(RECEIPTS_FILE), exist_ok=True)
            if os.path.exists(RECEIPTS_FILE) and (
                    os.path.getsize(RECEIPTS_FILE) + len(line.encode('utf-8')) > MAX_FILE_BYTES):
                os.replace(RECEIPTS_FILE, RECEIPTS_FILE + '.1')
            with open(RECEIPTS_FILE, 'a', encoding='utf-8') as stream:
                stream.write(line)
    except Exception:
        pass
