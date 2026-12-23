"""Browser text sending requires the matching server receipt (fully offline)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SparkBrowserAckTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-browser-ack-") as temporary:
            environment = os.environ.copy()
            for key in ("DOUYIN_CHAT_DATA_DIR", "SPARK_HOME"):
                environment.pop(key, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = ("import sys; sys.path.insert(0, 'src')\nimport app.paths\n"
                    "sys.path.insert(0, 'src/modules/spark')\n"
                    "from spark_backend import douyin_core as m, http_im\n"
                    "from unittest.mock import Mock, patch\n"
                    "import threading\n"
                    + textwrap.dedent(body))
            result = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                                    cwd=ROOT, env=environment, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_or_stale_editor_without_receipt_is_unconfirmed(self):
        self.run_isolated("""
            class Editor:
                def __init__(self, stale):
                    self.value, self.submitted, self.stale = '', False, stale
                    self.enter_count = 0
                @property
                def text(self):
                    if self.submitted and self.stale:
                        raise RuntimeError('stale editor')
                    return self.value
                def click(self):
                    pass
                def send_keys(self, *keys):
                    if keys == (m.Keys.ENTER,):
                        self.submitted, self.value = True, ''
                        self.enter_count += 1
                    elif keys == (m.Keys.DELETE,):
                        self.value = ''
                    elif len(keys) == 1:
                        self.value += keys[0]

            for stale in (False, True):
                editor = Editor(stale)
                sender = m.Douyin.__new__(m.Douyin)
                sender.driver, sender._io_lock = Mock(), threading.RLock()
                sender.driver.execute_script.return_value = True
                sender._open_friend = Mock(return_value=(True, None))
                sender._find_editor = Mock(return_value=editor)
                sender._browser_send_receipt = Mock(return_value=None)
                with patch.object(m.time, 'sleep'):
                    out = sender.Send_Frinder('friend', 'hello', 'sec-uid')
                assert not out.is_bool and '发送结果未确认' in out.string, out.string
                assert editor.enter_count == 1
                assert sender._editor_text(editor) == (None if stale else '')
                assert sender.driver.execute_script.call_args.args[0] == m._SEND_RECEIPT_STOP_JS
        """)

    def test_matching_server_receipt_is_required_and_client_id_is_forwarded(self):
        self.run_isolated("""
            sender = m.Douyin.__new__(m.Douyin)
            sender.driver = Mock()
            body, cmid = http_im.build_send_body('hello', '0:1:1:2', 1, 0)
            unrelated, _ = http_im.build_send_body('another message', '0:1:1:2', 1, 0)
            sender.driver.execute_script.return_value = [
                {'request': list(unrelated), 'response': [8, 0], 'status': 200},
                {'request': list(body), 'response': [8, 1], 'status': 200}]
            with patch.object(http_im, 'parse_send_response', return_value=(True, 'OK', 0)) as parse:
                out = sender._browser_send_receipt('token', 'hello')
            assert out.is_bool
            parse.assert_called_once_with(bytes([8, 1]), expected_client_message_id=cmid)

            sender.driver.execute_script.return_value = [
                {'request': list(unrelated), 'response': [8, 0], 'status': 200},
                {'request': [255], 'response': [8, 0], 'status': 200}]
            with patch.object(http_im, 'parse_send_response') as parse:
                assert sender._browser_send_receipt('token', 'hello') is None
                parse.assert_not_called()
        """)

    def test_business_rejection_and_missing_receipt_never_succeed(self):
        self.run_isolated("""
            import json
            sender = m.Douyin.__new__(m.Douyin)
            sender.driver = Mock()
            body, cmid = http_im.build_send_body('hello', '0:1:1:2', 1, 0)
            accepted = (http_im._f_varint(3, 0) + http_im._f_bytes(6,
                http_im._f_bytes(100, http_im._f_varint(1, 12345) +
                    http_im._f_varint(3, 0) + http_im._f_bytes(4, cmid) +
                    http_im._f_varint(5, 0) + http_im._f_bytes(6,
                        json.dumps({'status_code': 0})))))
            denied = (http_im._f_varint(3, 0) + http_im._f_bytes(6,
                http_im._f_bytes(100, http_im._f_varint(3, 5) + http_im._f_bytes(6,
                    json.dumps({'status_code': 5, 'status_msg': '风控拒绝'})))))
            for response, expected in ((accepted, True), (denied, False),
                                       (http_im._f_varint(3, 0), False)):
                sender.driver.execute_script.return_value = [{'request': list(body),
                    'response': list(response), 'status': 200}]
                out = sender._browser_send_receipt('token', 'hello')
                assert out is not None and out.is_bool == expected, out and out.string

            sender.driver.execute_script.return_value = [{'request': list(body),
                'response': [], 'status': 500}]
            out = sender._browser_send_receipt('token', 'hello')
            assert not out.is_bool and '未确认' in out.string
        """)

    def test_correlated_browser_receipts_record_only_safe_diagnostic_arguments(self):
        self.run_isolated("""
            import json
            from spark_backend import runtime
            sender = m.Douyin.__new__(m.Douyin)
            sender.driver = Mock()
            runtime.browser_account_id = 'browser-account'
            runtime.active_account_id = 'another-active-account'
            body, cmid = http_im.build_send_body('SECRET_TEXT', '0:1:1:2', 1, 0)
            unrelated, _ = http_im.build_send_body('UNRELATED_TEXT', '0:1:1:3', 1, 0)

            def response(code):
                receipt = (http_im._f_varint(1, 12345)
                    + http_im._f_varint(3, 0 if code == 0 else 3)
                    + http_im._f_bytes(4, cmid)
                    + http_im._f_varint(5, 0 if code == 0 else 2)
                    + http_im._f_bytes(6, json.dumps({'status_code': code})))
                return (http_im._f_varint(1, 100) + http_im._f_varint(3, 0)
                    + http_im._f_bytes(4, 'OK')
                    + http_im._f_bytes(6, http_im._f_bytes(100, receipt)))

            for code in (0, 8610):
                raw = response(code)
                sender.driver.execute_script.return_value = [
                    {'request': list(unrelated), 'response': list(raw), 'status': 200},
                    {'request': list(body), 'response': list(raw), 'status': 200}]
                with patch.object(http_im, '_record_send_response') as record:
                    out = sender._browser_send_receipt('token', 'SECRET_TEXT')
                assert out is not None and out.is_bool is (code == 0), out and out.string
                record.assert_called_once_with(raw, account_id='browser-account',
                    client_message_id=cmid, http_status=200, ok=(code == 0),
                    result_code=code, channel='browser')
                assert set(record.call_args.kwargs) == {
                    'account_id', 'client_message_id', 'http_status', 'ok',
                    'result_code', 'channel'}
                assert 'SECRET_TEXT' not in repr(record.call_args)
                assert 'UNRELATED_TEXT' not in repr(record.call_args)

            sender.driver.execute_script.return_value = [
                {'request': list(unrelated), 'response': list(response(0)), 'status': 200}]
            with patch.object(http_im, '_record_send_response') as record:
                assert sender._browser_send_receipt('token', 'SECRET_TEXT') is None
            record.assert_not_called()
        """)

    def test_enter_exception_is_unconfirmed_and_observer_is_removed(self):
        self.run_isolated("""
            sender = m.Douyin.__new__(m.Douyin)
            sender.driver, sender._io_lock = Mock(), threading.RLock()
            sender.driver.execute_script.return_value = True
            sender._open_friend = Mock(return_value=(True, None))
            editor = Mock()
            editor.text = 'hello'
            def keys(*values):
                if values == (m.Keys.ENTER,):
                    raise RuntimeError('connection lost after Enter')
            editor.send_keys.side_effect = keys
            sender._find_editor = Mock(return_value=editor)
            with patch.object(m.time, 'sleep'):
                out = sender.Send_Frinder('friend', 'hello')
            assert not out.is_bool and '发送结果未确认' in out.string
            assert sender.driver.execute_script.call_args.args[0] == m._SEND_RECEIPT_STOP_JS
        """)

    def test_unavailable_observer_prevents_submission(self):
        self.run_isolated("""
            sender = m.Douyin.__new__(m.Douyin)
            sender.driver, sender._io_lock = Mock(), threading.RLock()
            sender.driver.execute_script.return_value = False
            sender._open_friend = Mock(return_value=(True, None))
            editor = Mock()
            editor.text = 'hello'
            sender._find_editor = Mock(return_value=editor)
            with patch.object(m.time, 'sleep'):
                out = sender.Send_Frinder('friend', 'hello')
            assert not out.is_bool and '消息未提交' in out.string
            assert not any(call.args == (m.Keys.ENTER,) for call in editor.send_keys.call_args_list)
        """)

    def test_observer_captures_only_existing_send_requests_and_restores_functions(self):
        self.run_isolated(r'''
            import json, shutil, subprocess
            node = shutil.which('node')
            if not node:
                raise SystemExit(0)
            script = r"""
                const assert = require('node:assert/strict');
                const config = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
                let fetchCalls = 0, xhrCalls = 0;
                const nativeFetch = function() {
                    fetchCalls += 1;
                    return Promise.resolve({status:200, clone() { return {
                        arrayBuffer() { return Promise.resolve(new Uint8Array([8, 0]).buffer); }
                    }; }});
                };
                class Xhr {
                    open() {}
                    addEventListener(name, callback) { this.callback = callback; }
                    send() {
                        xhrCalls += 1;
                        this.responseType = 'arraybuffer';
                        this.response = new Uint8Array([8, 0]).buffer;
                        this.status = 200;
                        if (this.callback) queueMicrotask(() => this.callback());
                        return 'sent';
                    }
                }
                const nativeOpen = Xhr.prototype.open, nativeSend = Xhr.prototype.send;
                global.window = {fetch:nativeFetch, XMLHttpRequest:Xhr,
                    location:{href:'https://www.douyin.com/chat'}};
                const start = new Function(config.start), read = new Function(config.read),
                    stop = new Function(config.stop);
                (async () => {
                    assert.equal(start('token'), true);
                    assert.equal(start('another-token'), false);
                    await window.fetch('https://imapi.douyin.com/v1/message/send',
                        {body:new Uint8Array([9, 1, 2, 9]).subarray(1, 3)});
                    await window.fetch('https://imapi.douyin.com.evil/v1/message/send',
                        {body:new Uint8Array([7])});
                    await new Promise(setImmediate);
                    assert.deepEqual(read('wrong-token'), []);
                    let receipts = read('token');
                    assert.equal(receipts.length, 1);
                    assert.deepEqual(receipts[0], {request:[1,2], response:[8,0], status:200});
                    assert.deepEqual(read('token'), []);
                    const xhr = new Xhr();
                    xhr.open('POST', 'https://imapi.douyin.com/v1/message/send');
                    assert.equal(xhr.send(new Uint8Array([3,4])), 'sent');
                    await new Promise(setImmediate);
                    receipts = read('token');
                    assert.deepEqual(receipts, [{request:[3,4], response:[8,0], status:200}]);
                    assert.equal(fetchCalls, 2);
                    assert.equal(xhrCalls, 1);
                    // Observer failures must never prevent the original request.
                    class BrokenBuffer extends ArrayBuffer {
                        slice() { throw new Error('cannot snapshot body'); }
                    }
                    await window.fetch('https://imapi.douyin.com/v1/message/send',
                        {body:new BrokenBuffer(3)});
                    await window.fetch({get url() { throw new Error('URL getter failed'); }});
                    class BrokenBlob extends Blob {
                        arrayBuffer() { return Promise.reject(new Error('cannot read body')); }
                    }
                    await window.fetch('https://imapi.douyin.com/v1/message/send',
                        {body:new BrokenBlob(['hello'])});
                    const brokenXhr = new Xhr();
                    brokenXhr.open('POST', 'https://imapi.douyin.com/v1/message/send');
                    assert.equal(brokenXhr.send(new BrokenBuffer(3)), 'sent');
                    const unobservableXhr = new Xhr();
                    unobservableXhr.open('POST', 'https://imapi.douyin.com/v1/message/send');
                    unobservableXhr.addEventListener = () => { throw new Error('listener failed'); };
                    assert.equal(unobservableXhr.send(new Uint8Array([7])), 'sent');
                    await new Promise(setImmediate);
                    assert.equal(fetchCalls, 5);
                    assert.equal(xhrCalls, 3);
                    assert.deepEqual(read('token'), []);
                    stop('token');
                    assert.equal(window.fetch, nativeFetch);
                    assert.equal(Xhr.prototype.open, nativeOpen);
                    assert.equal(Xhr.prototype.send, nativeSend);
                    assert.equal(window.__sparkSendReceipt, undefined);
                })().catch(error => { console.error(error); process.exitCode = 1; });
            """
            result = subprocess.run([node, '-e', script], input=json.dumps({
                'start': m._SEND_RECEIPT_START_JS, 'read': m._SEND_RECEIPT_READ_JS,
                'stop': m._SEND_RECEIPT_STOP_JS}), capture_output=True, text=True, timeout=15)
            assert result.returncode == 0, result.stdout + result.stderr
        ''')


if __name__ == "__main__":
    unittest.main()
