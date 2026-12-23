"""续火花发送回执与报告的一致性测试，不发送真实消息。"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
_CLEAR_ENV = (
    "DOUYIN_CHAT_DATA_DIR", "SPARK_HOME", "AI_CHECKIN_HOME", "WB_AUTHS_DIR",
    "DOUBAO_CHECKIN_HOME", "QODER_SESSION_FILE", "WEIBO_CHAT_HOME",
    "WEIBO_CHAT_OUT", "WEIBO_CHAT_STATE", "WEIBO_CHAT_PROFILE",
    "TAOBAO_CHAT_HOME", "TAOBAO_CHAT_OUT", "TAOBAO_CHAT_PROFILE",
    "BILI_CHAT_HOME", "BILI_CHAT_OUT", "BILI_CHAT_STATE",
    "BILI_CHAT_PROFILE", "STARSKY_HOME",
)


class SparkDeliveryVerificationTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-receipt-test-") as temporary:
            environment = os.environ.copy()
            for key in _CLEAR_ENV:
                environment.pop(key, None)
            environment.update(
                APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = (
                "import sys\nsys.path.insert(0, 'src')\nimport app.paths\n"
                "sys.path.insert(0, 'src/modules/spark')\n"
                "import requests\nfrom unittest.mock import Mock\n"
                "requests.sessions.Session.request = Mock("
                "side_effect=AssertionError('Unexpected network request'))\n"
                + textwrap.dedent(body))
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", code], cwd=ROOT,
                env=environment, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_inner_rejection_overrides_outer_ok_and_message_id(self):
        self.run_isolated("""
            import json
            from spark_backend import http_im as m

            for extra in (
                {'status_code': 5, 'status_msg': '消息被拒绝'},
                {'status_code': 5, 'status_msg': {
                    'msg_content': {'tips': '消息被拒绝'}}},
            ):
                receipt = (m._f_varint(1, 123456) + m._f_varint(3, 0)
                           + m._f_bytes(4, 'offline-client-id') + m._f_varint(5, 0)
                           + m._f_bytes(6, json.dumps(extra).encode())
                           + m._f_bytes(10, '751'))
                raw = (m._f_varint(1, 100) + m._f_varint(3, 0)
                       + m._f_bytes(4, 'OK')
                       + m._f_bytes(6, m._f_bytes(100, receipt)))
                ok, message, code = m.parse_send_response(
                    raw, expected_client_message_id='offline-client-id')
                assert not ok and code == 5, (ok, message, code)
                assert '消息被拒绝' in message, message
        """)

    def test_outer_ok_without_complete_message_receipt_is_unconfirmed(self):
        self.run_isolated("""
            from spark_backend import http_im as m

            outer = m._f_varint(1, 100) + m._f_varint(3, 0)
            incomplete = (
                outer,
                b'{"status_code":0}',
                outer + m._f_bytes(6, m._f_bytes(100, m._f_varint(3, 0))),
                outer + m._f_bytes(6, m._f_bytes(100,
                    m._f_varint(1, 0) + m._f_varint(3, 0))),
                outer + m._f_bytes(6, m._f_bytes(100, m._f_varint(1, 123456))),
            )
            for raw in incomplete:
                ok, message, code = m.parse_send_response(raw)
                assert not ok, (raw.hex(), message, code)
                assert message and 'OK' != message, message

            accepted = outer + m._f_bytes(6, m._f_bytes(100,
                m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_bytes(4, 'offline-client-id') + m._f_varint(5, 0)
                + m._f_bytes(6, '{"status_code":0,"status_msg":""}')
                + m._f_bytes(10, '751')))
            ok, message, code = m.parse_send_response(
                accepted, expected_client_message_id='offline-client-id')
            assert ok and code == 0, (ok, message, code)
        """)

    def test_real_receipt_shape_requires_matching_client_message_id(self):
        self.run_isolated("""
            from spark_backend import http_im as m

            for returned_id, expected_ok in (
                ('offline-client-id', True), ('another-client-id', False),
            ):
                receipt = (m._f_varint(1, 123456) + m._f_varint(3, 0)
                    + m._f_bytes(4, returned_id) + m._f_varint(5, 0)
                    + m._f_bytes(6, '{"status_code":0,"status_msg":""}')
                    + m._f_bytes(10, '751'))
                raw = m._f_varint(3, 0) + m._f_bytes(6, m._f_bytes(100, receipt))
                ok, message, code = m.parse_send_response(
                    raw, expected_client_message_id='offline-client-id')
                assert ok is expected_ok, (ok, message, code)
                if not expected_ok:
                    assert '不匹配' in message, message

            # f5 是实测回执中的业务校验码；外层、f3、extra 均为零也不可覆盖拒绝。
            rejected = (m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_bytes(4, 'offline-client-id') + m._f_varint(5, 5)
                + m._f_bytes(6, '{"status_code":0,"status_msg":""}')
                + m._f_bytes(10, '751'))
            raw = m._f_varint(3, 0) + m._f_bytes(6, m._f_bytes(100, rejected))
            ok, message, code = m.parse_send_response(
                raw, expected_client_message_id='offline-client-id')
            assert not ok and code == 5, (ok, message, code)
        """)

    def test_unconfirmed_http_response_never_falls_back_to_browser(self):
        self.run_isolated("""
            from unittest.mock import Mock, patch
            from spark_backend import http_im as m, runtime, scheduler
            from spark_backend.utils import TrueString

            runtime.active_account_id = 'receipt-test'
            runtime.init = False
            runtime.driver = None
            runtime.douyin = None
            account = {'id': 'receipt-test', 'uid': '1', 'cookies': [
                {'name': 'sessionid', 'value': 'offline', 'domain': '.douyin.com'}]}
            raw_responses = (m._f_varint(3, 0), b'{"status_code":0}')
            with patch.object(m.account_store, 'get_account', return_value=account):
                for raw in raw_responses:
                    response = Mock(status_code=200, content=raw)
                    with patch.object(m.requests, 'post', return_value=response) as post:
                        result = scheduler.send_text_message('测试群', '离线测试', '123456')
                    assert not result.is_bool, result.string
                    assert getattr(result, 'retry_safe', None) is False
                    post.assert_called_once()
            assert runtime.douyin is None, 'HTTP failure must not initialize a browser'
        """)

    def test_rejected_send_cannot_create_scheduled_success_history(self):
        self.run_isolated("""
            import json
            from pathlib import Path
            from unittest.mock import Mock, patch
            from spark_backend import http_im as m, runtime, scheduler, history
            from spark_backend.risk_control import risk_state

            runtime.active_account_id = 'receipt-test'
            runtime.douyin = None
            runtime.init = False
            risk_state.update(paused=False, consecutive_failures=0, recent_messages=[])
            scheduler.config['task_jitter_minutes'] = 0
            account = {'id': 'receipt-test', 'uid': '1', 'cookies': [
                {'name': 'sessionid', 'value': 'offline', 'domain': '.douyin.com'}]}
            rejected = m._f_bytes(100, m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_bytes(4, 'offline-client-id') + m._f_varint(5, 0)
                + m._f_bytes(6, json.dumps(
                    {'status_code': 5, 'status_msg': '消息被拒绝'}).encode())
                + m._f_bytes(10, '751'))
            response = Mock(status_code=200, content=(
                m._f_varint(3, 0) + m._f_bytes(4, 'OK') + m._f_bytes(6, rejected)))
            task = scheduler.schedule_task(
                'receipt-task', '23:59', '测试群', '离线测试', sec_uid='123456')
            with patch.object(m.account_store, 'get_account', return_value=account), \
                    patch.object(m.requests, 'post', return_value=response) as post:
                scheduler.execute_task_send('receipt-task')
            post.assert_called_once()
            assert '成功' not in task['last_result'], task
            assert '消息被拒绝' in task['last_result'], task
            entries = json.loads(Path(history.HISTORY_FILE).read_text(encoding='utf-8'))
            assert len(entries) == 1 and entries[0]['ok'] is False, entries
            assert not risk_state['recent_messages'], risk_state
        """)

    def test_batch_report_counts_rejection_and_missing_receipts_as_failures(self):
        self.run_isolated("""
            import json
            from pathlib import Path
            from unittest.mock import Mock, patch
            import spark_main as service
            from spark_backend import http_im as m, runtime, scheduler, history, progress
            from spark_backend.risk_control import risk_state

            runtime.active_account_id = 'receipt-test'
            runtime.douyin = None
            runtime.init = False
            risk_state.update(paused=False, consecutive_failures=0, recent_messages=[])
            scheduler.config['max_consecutive_failures'] = 10
            account = {'id': 'receipt-test', 'uid': '1', 'cookies': [
                {'name': 'sessionid', 'value': 'offline', 'domain': '.douyin.com'}]}
            rejected = m._f_bytes(100, m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_bytes(4, 'offline-client-id') + m._f_varint(5, 0)
                + m._f_bytes(6, json.dumps(
                    {'status_code': 5, 'status_msg': '消息被拒绝'}).encode())
                + m._f_bytes(10, '751'))
            raws = [m._f_varint(3, 0) + m._f_bytes(6, rejected),
                    m._f_varint(3, 0), b'{"status_code":0}']
            task_ids = []
            for index in range(3):
                task_id = f'batch-receipt-{index}'
                task_ids.append(task_id)
                scheduler.schedule_task(
                    task_id, '23:59', f'测试群{index}', '离线测试', sec_uid='123456')
            progress.begin('batch', 3)
            with patch.object(m.account_store, 'get_account', return_value=account), \
                    patch.object(m.requests, 'post', side_effect=[
                        Mock(status_code=200, content=raw) for raw in raws]) as post, \
                    patch.object(service.time, 'sleep'):
                service._batch_send_worker(task_ids)
            state = progress.snapshot()
            assert post.call_count == 3, post.call_args_list
            assert state['done'] == 3 and not state['running'], state
            assert state['ok'] == 0 and state['fail'] == 3, state
            assert len(state['detail']) == 3, state
            assert all(item['ok'] is False for item in state['detail']), state
            assert '成功 0 个' in state['message'] and '失败 3 个' in state['message'], state
            entries = json.loads(Path(history.HISTORY_FILE).read_text(encoding='utf-8'))
            assert len(entries) == 3 and not any(item['ok'] for item in entries), entries
            assert not risk_state['recent_messages'], risk_state
        """)

    def test_confirmed_message_receipt_creates_scheduled_success_history(self):
        self.run_isolated("""
            import json
            from pathlib import Path
            from unittest.mock import Mock, patch
            from spark_backend import http_im as m, runtime, scheduler, history
            from spark_backend.risk_control import risk_state

            runtime.active_account_id = 'receipt-test'
            runtime.douyin = None
            runtime.init = False
            risk_state.update(paused=False, consecutive_failures=0, recent_messages=[])
            scheduler.config['task_jitter_minutes'] = 0
            account = {'id': 'receipt-test', 'uid': '1', 'cookies': [
                {'name': 'sessionid', 'value': 'offline', 'domain': '.douyin.com'}]}
            receipt = (m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_bytes(4, 'offline-client-id') + m._f_varint(5, 0)
                + m._f_bytes(6, '{"status_code":0,"status_msg":""}')
                + m._f_bytes(10, '751'))
            response = Mock(status_code=200, content=(
                m._f_varint(3, 0) + m._f_bytes(6, m._f_bytes(100, receipt))))
            Path(history.HISTORY_FILE).write_text('[]', encoding='utf-8')
            task = scheduler.schedule_task(
                'confirmed-task', '23:59', '测试群', '离线测试', sec_uid='123456')
            with patch.object(m.account_store, 'get_account', return_value=account), \
                    patch.object(m.uuid, 'uuid4', return_value='offline-client-id'), \
                    patch.object(m.requests, 'post', return_value=response) as post:
                scheduler.execute_task_send('confirmed-task')
            post.assert_called_once()
            assert task['last_result'] == '发送成功', task
            entries = json.loads(Path(history.HISTORY_FILE).read_text(encoding='utf-8'))
            assert len(entries) == 1 and entries[0]['ok'] is True, entries
            assert entries[0]['source'] == 'scheduled', entries
        """)


    def test_8610_is_not_retried_and_completed_http_attempts_have_diagnostics(self):
        self.run_isolated("""
            import json
            from pathlib import Path
            from unittest.mock import Mock, patch
            from spark_backend import http_im as m, runtime, scheduler, send_diagnostics as d

            runtime.active_account_id = 'receipt-test'
            runtime.douyin = None
            runtime.driver = None
            runtime.init = False
            account = {'id': 'receipt-test', 'uid': '1', 'cookies': [
                {'name': 'sessionid', 'value': 'SECRET_COOKIE', 'domain': '.douyin.com'}]}
            receipt = (m._f_varint(1, 123456) + m._f_varint(3, 0)
                + m._f_varint(5, 0) + m._f_bytes(6, '{"status_code":8610}'))
            responses = (b'{"status_code":8610}', m._f_varint(3, 8610),
                         m._f_varint(3, 0) + m._f_bytes(6, m._f_bytes(100, receipt)))
            for raw in responses:
                with patch.object(m.account_store, 'get_account', return_value=account), \
                        patch.object(m.requests, 'post', return_value=Mock(status_code=200, content=raw)) as post:
                    result = scheduler.send_text_message('offline-contact', 'SECRET_TEXT', '123456')
                assert not result.is_bool and not result.retry_safe
                assert '8610' in result.string, result.string
                post.assert_called_once()
            assert runtime.douyin is None, 'Rejected HTTP sends must not start a browser'
            text = Path(d.RECEIPTS_FILE).read_text(encoding='utf-8')
            assert 'SECRET' not in text and 'offline-contact' not in text, text
            entries = [json.loads(line) for line in text.splitlines()]
            assert len(entries) == 3, entries
            assert [entry['error_sources'] for entry in entries] == [
                ['json.status_code'], ['envelope.status_code'], ['body.extra.status_code']], entries
            assert all(entry['ok'] is False and entry['result_code'] == 8610 for entry in entries), entries
        """)


if __name__ == '__main__':
    unittest.main()
