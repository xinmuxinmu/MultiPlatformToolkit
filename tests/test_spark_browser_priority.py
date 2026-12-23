"""Existing account browsers take priority; submitted sends never change channels."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SparkBrowserPriorityTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-browser-priority-") as temporary:
            environment = os.environ.copy()
            for key in ("DOUYIN_CHAT_DATA_DIR", "SPARK_HOME"):
                environment.pop(key, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = ("import sys; sys.path.insert(0, 'src')\nimport app.paths\n"
                    "sys.path.insert(0, 'src/modules/spark')\n"
                    "from types import SimpleNamespace\nimport threading\n"
                    "from unittest.mock import Mock, patch\nimport requests\n"
                    "requests.sessions.Session.request = Mock(side_effect=AssertionError('Unexpected network request'))\n"
                    "from spark_backend import http_im, runtime, scheduler\n"
                    "from spark_backend.utils import TrueString\n"
                    "runtime.active_account_id = 'current-account'\n"
                    "runtime.browser_account_id = None\n"
                    "runtime.init = False\nruntime.driver = None\nruntime.douyin = None\n"
                    "runtime.Login_is_bool = False\nruntime.login_pending = None\n"
                    "def ready_browser():\n"
                    "    driver = Mock()\n    driver.window_handles = ['chat-tab']\n"
                    "    sender = SimpleNamespace(driver=driver, _io_lock=threading.RLock(),\n"
                    "        Send_Frinder=Mock(return_value=TrueString(True, 'OK')))\n"
                    "    runtime.driver, runtime.douyin, runtime.init = driver, sender, True\n"
                    "    runtime.browser_account_id = runtime.active_account_id\n"
                    "    runtime.Login_is_bool = True\n    return sender\n"
                    + textwrap.dedent(body))
            result = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                                    cwd=ROOT, env=environment, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_current_browser_sends_once_without_trying_http(self):
        self.run_isolated("""
            sender = ready_browser()
            stages = []
            def browser_send(name, text, sec_uid, on_stage=None):
                assert (name, text, sec_uid) == ('friend', 'hello', 'target-id')
                on_stage('等待发送确认')
                return TrueString(True, 'OK')
            sender.Send_Frinder.side_effect = browser_send
            with patch.object(http_im, 'send_text') as http_send:
                result = scheduler.send_text_message('friend', 'hello', 'target-id', on_stage=stages.append)
            assert result.is_bool, result.string
            sender.Send_Frinder.assert_called_once()
            http_send.assert_not_called()
            assert stages and all('浏览器' in stage for stage in stages), stages
            assert any('等待发送确认' in stage for stage in stages), stages
        """)

    def test_browser_rejection_or_uncertain_result_never_retries_over_http(self):
        self.run_isolated("""
            sender = ready_browser()
            for message in ('发送失败（status_code=8610）', '发送结果未确认，请检查聊天记录',
                            '无法观察浏览器发送回执，消息未提交'):
                outcome = TrueString(False, message)
                sender.Send_Frinder.reset_mock()
                sender.Send_Frinder.return_value = outcome
                with patch.object(http_im, 'send_text') as http_send:
                    result = scheduler.send_text_message('friend', 'hello', 'target-id')
                assert not result.is_bool and message in result.string, result.string
                sender.Send_Frinder.assert_called_once()
                http_send.assert_not_called()
        """)

    def test_browser_exception_does_not_trigger_another_submission(self):
        self.run_isolated("""
            sender = ready_browser()
            sender.Send_Frinder.side_effect = RuntimeError('connection lost after Enter')
            with patch.object(http_im, 'send_text') as http_send:
                result = scheduler.send_text_message('friend', 'hello', 'target-id')
            assert not result.is_bool, result.string
            sender.Send_Frinder.assert_called_once()
            http_send.assert_not_called()
        """)

    def test_no_browser_uses_http_once_without_starting_a_browser(self):
        self.run_isolated("""
            stages = []
            outcome = TrueString(True, 'OK')
            with patch.object(http_im, 'send_text', return_value=outcome) as http_send:
                result = scheduler.send_text_message('friend', 'hello', 'target-id', on_stage=stages.append)
            assert result is outcome
            http_send.assert_called_once_with('current-account', 'friend', 'target-id', 'hello')
            assert any('HTTP' in stage for stage in stages), stages
            assert runtime.driver is None and runtime.douyin is None
            assert 'selenium.webdriver' not in sys.modules
        """)

    def test_closed_browser_can_use_http_before_any_browser_submission(self):
        self.run_isolated("""
            sender = ready_browser()
            runtime.driver.window_handles = []
            with patch.object(http_im, 'send_text', return_value=TrueString(True, 'OK')) as http_send:
                result = scheduler.send_text_message('friend', 'hello', 'target-id')
            assert result.is_bool, result.string
            http_send.assert_called_once()
            sender.Send_Frinder.assert_not_called()
        """)

    def test_existing_unready_login_or_wrong_account_browser_never_sends(self):
        self.run_isolated("""
            for invalid in ('uninitialized', 'login-pending', 'wrong-account', 'unknown-account',
                            'different-driver', 'missing-sender', 'missing-driver'):
                sender = ready_browser()
                if invalid == 'uninitialized':
                    runtime.init = False
                elif invalid == 'login-pending':
                    runtime.login_pending = {'account_id': 'current-account'}
                elif invalid == 'wrong-account':
                    runtime.browser_account_id = 'another-account'
                elif invalid == 'unknown-account':
                    runtime.browser_account_id = None
                elif invalid == 'different-driver':
                    sender.driver = Mock()
                elif invalid == 'missing-sender':
                    runtime.douyin = None
                elif invalid == 'missing-driver':
                    runtime.driver = None
                with patch.object(http_im, 'send_text') as http_send:
                    result = scheduler.send_text_message('friend', 'hello', 'target-id')
                assert not result.is_bool, (invalid, result.string)
                sender.Send_Frinder.assert_not_called()
                http_send.assert_not_called()
                runtime.login_pending = None
        """)

    def test_only_explicitly_dead_sessions_use_http_after_a_probe_error(self):
        self.run_isolated("""
            from selenium.common.exceptions import InvalidSessionIdException, NoSuchWindowException
            for error, may_use_http in ((InvalidSessionIdException('closed'), True),
                                        (NoSuchWindowException('closed'), True),
                                        (RuntimeError('probe timed out'), False)):
                sender = ready_browser()
                class Driver:
                    @property
                    def window_handles(self):
                        raise error
                runtime.driver = sender.driver = Driver()
                with patch.object(http_im, 'send_text', return_value=TrueString(True, 'OK')) as http_send:
                    result = scheduler.send_text_message('friend', 'hello', 'target-id')
                assert result.is_bool is may_use_http, (error, result.string)
                assert http_send.call_count == int(may_use_http), (error, http_send.call_count)
                sender.Send_Frinder.assert_not_called()
        """)

    def test_account_and_browser_locks_cover_the_selected_browser_send(self):
        self.run_isolated("""
            sender = ready_browser()
            class TrackedLock:
                held = False
                def __enter__(self):
                    assert not self.held
                    self.held = True
                def __exit__(self, *exc):
                    self.held = False
            account_lock, browser_lock = TrackedLock(), TrackedLock()
            runtime.account_lock, sender._io_lock = account_lock, browser_lock
            def send(*args, **kwargs):
                assert account_lock.held, 'Account may change during send'
                assert browser_lock.held, 'Concurrent browser work may change the conversation'
                return TrueString(True, 'OK')
            sender.Send_Frinder.side_effect = send
            with patch.object(http_im, 'send_text') as http_send:
                result = scheduler.send_text_message('friend', 'hello', 'target-id')
            assert result.is_bool, result.string
            assert not account_lock.held and not browser_lock.held
            sender.Send_Frinder.assert_called_once()
            http_send.assert_not_called()
        """)

    def test_progress_callback_failure_cannot_change_channel_or_abort_submission(self):
        self.run_isolated("""
            def broken_stage(_text):
                raise RuntimeError('UI is gone')
            sender = ready_browser()
            def send(name, text, sec_uid, on_stage=None):
                on_stage('正在打开会话')
                return TrueString(True, 'OK')
            sender.Send_Frinder.side_effect = send
            with patch.object(http_im, 'send_text') as http_send:
                result = scheduler.send_text_message('friend', 'hello', 'target-id', on_stage=broken_stage)
            assert result.is_bool, result.string
            sender.Send_Frinder.assert_called_once()
            http_send.assert_not_called()
            runtime.driver = runtime.douyin = None
            runtime.init = False
            with patch.object(http_im, 'send_text', return_value=TrueString(True, 'OK')) as http_send:
                result = scheduler.send_text_message('friend', 'hello', 'target-id', on_stage=broken_stage)
            assert result.is_bool, result.string
            http_send.assert_called_once()
        """)


if __name__ == "__main__":
    unittest.main()
