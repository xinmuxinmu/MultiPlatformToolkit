"""Safe send receipt diagnostics; all data and network are isolated."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SparkSendDiagnosticsTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix='toolkit-spark-diagnostics-') as temporary:
            environment = os.environ.copy()
            for name in ('DOUYIN_CHAT_DATA_DIR', 'SPARK_HOME'):
                environment.pop(name, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES='1', PYTHONUTF8='1')
            code = ("import sys; sys.path.insert(0, 'src')\nimport app.paths\n"
                    "sys.path.insert(0, 'src/modules/spark')\n"
                    "import json; from pathlib import Path\n"
                    "from unittest.mock import Mock, patch\n"
                    "import requests\n"
                    "requests.sessions.Session.request = Mock(side_effect=AssertionError('No network'))\n"
                    "from spark_backend import send_diagnostics as d, http_im as m\n"
                    "CMID = '43f9770d-0f31-4bfc-8054-4fab918fd147'\n"
                    "def record(raw, **kwargs):\n"
                    "    return d.record_send_response(raw, account_id='offline-account', client_message_id=CMID, http_status=200, ok=kwargs.get('ok', False), result_code=kwargs.get('code', 8610), **{k: v for k, v in kwargs.items() if k == 'channel'})\n"
                    + textwrap.dedent(body))
            completed = subprocess.run(
                [sys.executable, '-X', 'utf8', '-c', code], cwd=ROOT, env=environment,
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_numeric_error_sources_are_distinguished(self):
        self.run_isolated("""
            receipt = (m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_bytes(4, CMID) + m._f_varint(5, 0)
                + m._f_bytes(6, json.dumps({'status_code': 8610})))
            records = [
                (b'{"status_code":8610}', 'json.status_code'),
                (m._f_varint(3, 8610), 'envelope.status_code'),
                (m._f_varint(3, 0) + m._f_bytes(6, m._f_bytes(100, receipt)), 'body.extra.status_code'),
            ]
            for raw, source in records:
                assert record(raw) is None
            entries = [json.loads(line) for line in Path(d.RECEIPTS_FILE).read_text().splitlines()]
            assert len(entries) == 3
            for entry, (_, source) in zip(entries, records):
                assert entry['statuses'][source] == 8610, entry
                assert entry['error_sources'] == [source], entry
                assert entry['ok'] is False
        """)

    def test_success_retains_only_allowlisted_metadata(self):
        self.run_isolated("""
            extra = {'status_code': 0, 'token': 'SECRET_TOKEN', 'cookie': 'SECRET_COOKIE',
                     'status_msg': {'msg_content': {'tips': 'SECRET_PRIVATE_MESSAGE'}}}
            receipt = (m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_bytes(4, CMID) + m._f_varint(5, 0)
                + m._f_bytes(6, json.dumps(extra))
                + m._f_bytes(10, 'SECRET_BODY_AND_CONTACT'))
            raw = (m._f_varint(1, 100) + m._f_varint(2, 321) + m._f_varint(3, 0)
                + m._f_bytes(4, 'SECRET_OUTER_TEXT') + m._f_bytes(6, m._f_bytes(100, receipt)))
            record(raw, ok=True, code=0)
            text = Path(d.RECEIPTS_FILE).read_text()
            assert 'SECRET' not in text, text
            entry = json.loads(text)
            assert entry['ok'] is True and entry['result_code'] == 0
            assert entry['server_message_id'] == '123456'
            assert entry['client_message_id'] == CMID and entry['account_id'] == 'offline-account'
            assert entry['cmd'] == 100 and entry['seq'] == 321
            assert entry['error_sources'] == [] and entry['response_format'] == 'protobuf'
        """)

    def test_channel_is_allowlisted_and_legacy_default_is_http(self):
        self.run_isolated("""
            raw = b'{\"status_code\":8610,\"text\":\"SECRET_MESSAGE\"}'
            record(raw)
            for channel in ('http', 'browser', 'SECRET_CHANNEL', None, 1, [], {}):
                record(raw, channel=channel)
            text = Path(d.RECEIPTS_FILE).read_text()
            entries = [json.loads(line) for line in text.splitlines()]
            assert len(entries) == 8
            assert [entry['channel'] for entry in entries[:3]] == ['http', 'http', 'browser']
            assert all('channel' not in entry for entry in entries[3:]), entries
            assert 'SECRET' not in text, text
            assert all(entry['statuses']['json.status_code'] == 8610 for entry in entries)
        """)

    def test_wrapper_preserves_channel_and_never_changes_send_outcome(self):
        self.run_isolated("""
            metadata = dict(account_id='offline-account', client_message_id=CMID,
                            http_status=200, ok=False, result_code=8610)
            raw = b'{\"status_code\":8610}'
            with patch.object(d, 'record_send_response') as sink:
                assert m._record_send_response(raw, **metadata) is None
                sink.assert_called_once_with(raw, **metadata, channel='http')
                sink.reset_mock()
                assert m._record_send_response(raw, **metadata, channel='browser') is None
                sink.assert_called_once_with(raw, **metadata, channel='browser')
            with patch.object(d, 'record_send_response', side_effect=OSError('disk unavailable')):
                assert m._record_send_response(raw, **metadata, channel='browser') is None
        """)

    def test_invalid_and_non_numeric_values_never_leak_or_raise(self):
        self.run_isolated("""
            raw_inputs = (None, b'', b'\\x80', b'{broken',
                b'{"status_code":"SECRET_STATUS","token":"SECRET_TOKEN"}',
                b'{"status_code":true}')
            for raw in raw_inputs:
                assert record(raw) is None
            text = Path(d.RECEIPTS_FILE).read_text()
            assert 'SECRET' not in text, text
            entries = [json.loads(line) for line in text.splitlines()]
            assert len(entries) == len(raw_inputs)
            assert all(not entry['statuses'] for entry in entries), entries
            with patch.object(d.os, 'makedirs', side_effect=OSError('disk unavailable')):
                assert record(b'{"status_code":8610}') is None
        """)

    def test_rotates_one_backup_and_serializes_concurrent_writes(self):
        self.run_isolated("""
            from concurrent.futures import ThreadPoolExecutor
            path = Path(d.RECEIPTS_FILE)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('first-original')
            d.MAX_FILE_BYTES = 1
            record(b'{"status_code":8610}')
            assert Path(str(path) + '.1').read_text() == 'first-original'
            first = path.read_text()
            record(b'{"status_code":8610}')
            assert Path(str(path) + '.1').read_text() == first
            assert not Path(str(path) + '.2').exists()
            d.MAX_FILE_BYTES = 1024 * 1024
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda _: record(b'{"status_code":8610}'), range(32)))
            lines = path.read_text().splitlines()
            assert len(lines) == 33
            assert all(json.loads(line)['statuses']['json.status_code'] == 8610 for line in lines)
        """)


if __name__ == '__main__':
    unittest.main()
