"""火花续期纯 HTTP 发送测试（离线，不打开浏览器、不发真实网络请求）。"""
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


class SparkHttpImTests(unittest.TestCase):
    def run_isolated(self, body, *, schedules_enabled=False):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-http-test-") as temporary:
            environment = os.environ.copy()
            for key in _CLEAR_ENV:
                environment.pop(key, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            if schedules_enabled:
                environment.pop("APP_DISABLE_SCHEDULES", None)
            code = ("import sys\nsys.path.insert(0, 'src')\nimport app.paths\n"
                    "sys.path.insert(0, 'src/modules/spark')\n"
                    + textwrap.dedent(body))
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", code],
                cwd=ROOT, env=environment, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_protobuf_body_and_response_parsing(self):
        self.run_isolated("""
            import json
            from spark_backend import http_im as m

            body, cmid = m.build_send_body(
                '你好\\n世界', '7549560043952259603', 2, 7549560043952259603,
                seq=20001, now_ms=1700000000000)
            top = {}
            for fn, wt, value in m._parse_fields(body):
                top.setdefault(fn, []).append(value)
            assert top[1] == [100] and top[2] == [20001]
            assert top[3] == [b'0.1.8'] and top[7] == [b'0d50935:feat/pc-im-group']
            assert top[11] == [b'douyin_pc'] and top[21] == [b'douyin_web']
            assert top[22] == [b'web_sdk'] and top[18] == [1]

            meta = []
            for raw in top[15]:
                meta.append({fn: value for fn, wt, value in m._parse_fields(raw)})
            keys = [item.get(1) for item in meta]
            assert b'identity_security_token' not in keys
            assert b'app_name' in keys and b'session_aid' in keys

            inner_wrap = top[8][0]
            inner100 = [v for fn, wt, v in m._parse_fields(inner_wrap) if fn == 100][0]
            msg = {}
            for fn, wt, value in m._parse_fields(inner100):
                msg.setdefault(fn, []).append((wt, value))
            assert msg[1][0][1] == b'7549560043952259603'
            assert msg[2][0][1] == 2 and msg[3][0][1] == 7549560043952259603
            content = json.loads(msg[4][0][1].decode('utf-8'))
            assert content == {'aweType': 700, 'type': 0, 'richTextInfos': [], 'text': '你好\\n世界'}
            kvs = {}
            for wt, raw in msg[5]:
                kv = {fn: value for fn, wt2, value in m._parse_fields(raw)}
                kvs[kv[1].decode('utf-8')] = kv[2].decode('utf-8')
            assert kvs['s:client_message_id'] == cmid
            assert kvs['s:stime'] == '1700000000000.5'
            assert msg[6][0][1] == 7 and msg[7][0][1] == b''
            assert msg[8][0][1].decode('utf-8') == cmid

            body2, _ = m.build_send_body('私聊', '0:1:54419393544:4490842525664477', 1, 0, seq=3)
            inner2 = [v for fn, wt, v in m._parse_fields(body2) if fn == 8][0]
            msg2 = {}
            for fn, wt, value in m._parse_fields(
                    [v for fn, wt, v in m._parse_fields(inner2) if fn == 100][0]):
                msg2.setdefault(fn, []).append(value)
            assert msg2[1] == [b'0:1:54419393544:4490842525664477']
            assert msg2[2] == [1] and msg2[3] == [0]

            ok, text, code = m.parse_send_response(
                m._f_varint(1, 100) + m._f_varint(3, 0) + m._f_bytes(4, 'OK')
                + m._f_bytes(6, m._f_bytes(100, m._f_varint(1, 123) + m._f_varint(3, 0))))
            assert ok and code == 0 and text == 'OK'

            ok, text, code = m.parse_send_response(
                m._f_varint(3, 8) + m._f_bytes(4, '用户未登录'))
            assert not ok and code == 8 and '未登录' in text

            ok, text, code = m.parse_send_response(
                json.dumps({'status_code': 8, 'status_msg': '用户未登录'}).encode())
            assert not ok and code == 8 and '未登录' in text

            nested = m._f_bytes(100, m._f_varint(3, 5) + m._f_bytes(
                6, json.dumps({'status_code': 5, 'status_msg': '风控'}).encode()))
            ok, text, code = m.parse_send_response(
                m._f_varint(3, 7) + m._f_bytes(4, '') + m._f_bytes(6, nested))
            assert not ok and code == 5 and '风控' in text
        """)

    def test_send_text_group_and_private_without_browser(self):
        self.run_isolated("""
            import json
            import os
            from pathlib import Path
            from unittest.mock import Mock, patch
            from spark_backend import http_im as m
            from spark_backend import runtime
            from spark_backend.config import DATA_DIR
            from spark_backend.friends_store import save_friends

            runtime.active_account_id = 'acc1'
            runtime.douyin = None
            runtime.init = False
            account = {
                'id': 'acc1', 'uid': '54419393544',
                'cookies': [
                    {'name': 'sessionid', 'value': 'sess', 'domain': '.douyin.com'},
                    {'name': 'foreign', 'value': 'x', 'domain': '.example.com'},
                ],
            }
            success = (m._f_varint(1, 100) + m._f_varint(3, 0) + m._f_bytes(4, 'OK')
                       + m._f_bytes(6, m._f_bytes(100, m._f_varint(1, 123) + m._f_varint(3, 0))))
            calls = []

            def fake_post(url, data=None, headers=None, cookies=None, timeout=None):
                calls.append({'url': url, 'data': data, 'headers': headers, 'cookies': cookies})
                if 'im/user/info' in url:
                    resp = Mock()
                    resp.status_code = 200
                    resp.raise_for_status = lambda: None
                    resp.json = lambda: {'status_code': 0, 'data': [
                        {'sec_uid': 'MS4wTEST', 'uid': '4490842525664477', 'nickname': '猜猜'}]}
                    return resp
                resp = Mock()
                resp.status_code = 200
                resp.content = success
                return resp

            save_friends([{'name': '猜猜', 'avatar': '', 'fire': '', 'id': 'MS4wTEST'}], 'acc1')
            with patch.object(m.account_store, 'get_account', return_value=account), \\
                    patch.object(m.requests, 'post', side_effect=fake_post):
                out = m.send_text('acc1', '备份', '7549560043952259603', '群消息')
                assert out.is_bool and out.string == 'OK'
                out = m.send_text('acc1', '猜猜', 'MS4wTEST', '私聊消息')
                assert out.is_bool and out.string == 'OK'
                out = m.send_text('acc1', '猜猜', 'MS4wTEST', '私聊缓存')
                assert out.is_bool
                out = m.send_text('acc1', '猜猜', '', '私聊好友缓存')
                assert out.is_bool

            send_calls = [c for c in calls if c['url'] == m.IMAPI_SEND_URL]
            info_calls = [c for c in calls if 'im/user/info' in c['url']]
            assert len(send_calls) == 4 and len(info_calls) == 1
            for call in send_calls:
                assert call['cookies'] == {'sessionid': 'sess'}
                assert call['headers']['Content-Type'] == 'application/x-protobuf'
                assert 'a_bogus' not in call['url'] and 'msToken' not in call['headers']
            assert json.loads(info_calls[0]['data']['sec_user_ids']) == ['MS4wTEST']

            def conv_of(body):
                inner = [v for fn, wt, v in m._parse_fields(body) if fn == 8][0]
                msg = {}
                for fn, wt, value in m._parse_fields(
                        [v for fn, wt, v in m._parse_fields(inner) if fn == 100][0]):
                    msg.setdefault(fn, []).append(value)
                return msg[1][0].decode(), msg[2][0], msg[3][0]

            assert conv_of(send_calls[0]['data']) == ('7549560043952259603', 2, 7549560043952259603)
            for call in send_calls[1:]:
                assert conv_of(call['data']) == ('0:1:54419393544:4490842525664477', 1, 0)

            cache_path = Path(DATA_DIR) / 'http_uid_cache_acc1.json'
            assert json.loads(cache_path.read_text(encoding='utf-8')) == {'MS4wTEST': '4490842525664477'}
        """)

    def test_send_text_error_paths(self):
        self.run_isolated("""
            from unittest.mock import Mock, patch
            from spark_backend import http_im as m
            from spark_backend import runtime

            runtime.active_account_id = 'acc1'
            runtime.douyin = None
            with patch.object(m.account_store, 'get_account', return_value=None):
                out = m.send_text('acc1', '备份', '7549', 'hi')
                assert not out.is_bool and '账号不存在' in out.string
            with patch.object(m.account_store, 'get_account', return_value={
                    'id': 'acc1', 'uid': '1', 'cookies': [{'name': 'x', 'value': 'y', 'domain': '.douyin.com'}]}):
                out = m.send_text('acc1', '备份', '7549', 'hi')
                assert not out.is_bool and '未登录' in out.string
            account = {'id': 'acc1', 'uid': '1', 'cookies': [
                {'name': 'sessionid', 'value': 's', 'domain': '.douyin.com'}]}
            with patch.object(m.account_store, 'get_account', return_value=account):
                out = m.send_text('acc1', '备份', '7549', '   ')
                assert not out.is_bool and '消息内容为空' in out.string

                resp = Mock(status_code=500, content=b'')
                with patch.object(m.requests, 'post', return_value=resp):
                    out = m.send_text('acc1', '备份', '7549', 'hi')
                    assert not out.is_bool and 'HTTP 500' in out.string

                resp = Mock(status_code=200, content=(
                    m._f_varint(3, 8) + m._f_bytes(4, '用户未登录')))
                with patch.object(m.requests, 'post', return_value=resp):
                    out = m.send_text('acc1', '备份', '7549', 'hi')
                    assert not out.is_bool and '登录已过期' in out.string

                info = Mock(status_code=200)
                info.raise_for_status = lambda: None
                info.json = lambda: {'status_code': 0, 'data': []}
                send_mock = Mock()
                with patch.object(m.requests, 'post', side_effect=[info, send_mock]):
                    out = m.send_text('acc1', '猜猜', 'MS4wMISSING', 'hi')
                    assert not out.is_bool and '未查到' in out.string
                    send_mock.assert_not_called()
        """)

    def test_receipt_correlation_business_checks_and_malformed_responses(self):
        self.run_isolated("""
            import json
            from spark_backend import http_im as m

            def response(receipt):
                return (m._f_varint(1, 100) + m._f_varint(3, 0)
                        + m._f_bytes(4, 'OK') + m._f_bytes(6, m._f_bytes(100, receipt)))

            receipt = (m._f_varint(1, 123) + m._f_varint(3, 0)
                       + m._f_bytes(4, 'this-send') + m._f_varint(5, 0))
            assert m.parse_send_response(response(receipt), 'this-send')[0]
            ok, msg, code = m.parse_send_response(response(receipt), 'another-send')
            assert not ok and '不匹配' in msg

            denied = (m._f_varint(1, 123) + m._f_varint(3, 0) + m._f_varint(5, 99)
                      + m._f_bytes(6, json.dumps({'status_code': 99, 'status_msg': '拒绝发送'}).encode()))
            ok, msg, code = m.parse_send_response(response(denied))
            assert not ok and code == 99 and '拒绝发送' in msg
            denied = receipt + m._f_bytes(6, json.dumps({
                'status_code': 5, 'status_msg': {'msg_content': {'tips': '暂不能发送'}}}).encode())
            assert m.parse_send_response(response(denied)) == (False, '暂不能发送', 5)

            for raw in (response(receipt + m._f_bytes(6, b'{broken')),
                        response(receipt + m._f_bytes(6, b'[]')),
                        response(receipt + m._f_bytes(6, b'{"status_code":false}')),
                        response(receipt + m._f_varint(1, 456)),
                        response(receipt)[:-1], b'\\x00', b'\\x80' * 12, b'\\x09\\x00'):
                assert not m.parse_send_response(raw)[0], raw
        """)

    def test_deliver_task_and_routes_work_without_browser(self):
        self.run_isolated("""
            from unittest.mock import Mock, patch
            from spark_backend import runtime, scheduler, progress
            from spark_backend.utils import TrueString

            runtime.douyin = None
            runtime.init = False
            runtime.driver = None

            task = {'name': '备份', 'sec_uid': '7549560043952259603', 'msg': '你好',
                    'send_type': 'text'}
            with patch('spark_backend.http_im.send_text', return_value=TrueString(True, 'OK')) as send:
                ok, err, desc = scheduler.deliver_task(task)
                assert ok and err is None and desc == '你好'
                assert send.call_args.args[1:] == ('备份', '7549560043952259603', '你好')

            with patch('spark_backend.http_im.send_text', return_value=TrueString(False, '未登录')):
                ok, err, desc = scheduler.deliver_task(dict(task))
                assert not ok and err == '未登录'

            sticker = dict(task, send_type='sticker', sticker_src='local.png')
            ok, err, desc = scheduler.deliver_task(sticker)
            assert not ok and '浏览器未初始化' in err

            both = dict(task, send_type='both', sticker_src='local.png')
            with patch('spark_backend.http_im.send_text', return_value=TrueString(True, 'OK')), \\
                    patch.object(scheduler.time, 'sleep'):
                ok, err, desc = scheduler.deliver_task(both)
                assert not ok and '文字已发送' in err and '浏览器未初始化' in err

            # 已有当前账号的浏览器时直接使用网页，不先尝试 HTTP。
            import threading
            runtime.douyin = Mock()
            runtime.init = True
            runtime.driver = Mock()
            runtime.driver.window_handles = ['chat']
            runtime.douyin.driver = runtime.driver
            runtime.douyin._io_lock = threading.RLock()
            runtime.browser_account_id = runtime.active_account_id
            runtime.Login_is_bool = True
            runtime.login_pending = None
            runtime.douyin.Send_Frinder.return_value = TrueString(True, 'OK')
            with patch('spark_backend.http_im.send_text') as http_send:
                out = scheduler.send_text_message('猜猜', 'hi', 'MS4wTEST')
                assert out.is_bool
                runtime.douyin.Send_Frinder.assert_called_once()
                http_send.assert_not_called()
            runtime.douyin = None
            runtime.init = False
            runtime.driver = None
            runtime.browser_account_id = None

            import spark_main as service
            with patch.object(service, 'send_text_message', return_value=TrueString(True, 'OK')) as send:
                res = service.Send(name='备份', text='hi', sec_uid='7549560043952259603',
                                   authorization=None)
                assert res == {'code': 200, 'data': 'Send successfully'}, res
                assert send.call_count == 1

            scheduler.schedule_task('23:59_备份', '23:59', '备份', '你好',
                                    sec_uid='7549560043952259603')
            with patch.object(service, 'deliver_task', return_value=(True, None, '你好')):
                res = service.run_time_once('23:59_备份', authorization=None)
                assert res['code'] == 200 and '已发送给 备份' in res['data'], res
            progress.finish('test cleanup')

            scheduler.schedule_task('22:00_备份', '22:00', '备份', '你好',
                                    sec_uid='7549560043952259603')
            with patch.object(service.threading, 'Thread') as thread_cls:
                res = service.run_batch_once({'task_ids': ['22:00_备份']}, authorization=None)
                assert res['code'] == 200 and res.get('job_id'), res
                thread_cls.assert_called_once()
            assert 'selenium.webdriver' not in sys.modules
        """)

    def test_lifespan_starts_spark_scheduler_without_browser_when_enabled(self):
        self.run_isolated("""
            import asyncio
            from unittest.mock import patch, AsyncMock
            import app.server as server
            from spark_backend import scheduler as spark_scheduler

            async def main():
                with patch.object(spark_scheduler, 'restore_tasks') as restore, \\
                        patch.object(spark_scheduler, 'start_scheduler') as start, \\
                        patch('modules.ai_checkin.core.start_scheduler') as ai_start, \\
                        patch('modules.ai_checkin.core.stop_scheduler') as ai_stop, \\
                        patch('modules.qq_tasks.scheduler.start_scheduler') as qq_start, \\
                        patch('modules.qq_tasks.scheduler.stop_scheduler') as qq_stop, \\
                        patch('modules.amap.scheduler.start_scheduler') as amap_start, \\
                        patch('modules.amap.scheduler.stop_scheduler') as amap_stop, \\
                        patch.object(server, 'shutdown_douyin_accounts', AsyncMock()):
                    async with server.lifespan(server.app):
                        restore.assert_called_once_with()
                        start.assert_called_once_with()
                        ai_start.assert_called_once_with()
                        qq_start.assert_called_once_with()
                        amap_start.assert_called_once_with()
            asyncio.run(main())
        """, schedules_enabled=True)


if __name__ == "__main__":
    unittest.main()
