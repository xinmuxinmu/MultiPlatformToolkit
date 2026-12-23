"""A task keeps its account throughout content generation and delivery, offline."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SparkAccountDeliveryLockTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-delivery-lock-") as temporary:
            environment = os.environ.copy()
            for key in ("DOUYIN_CHAT_DATA_DIR", "SPARK_HOME"):
                environment.pop(key, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = (
                "import sys; sys.path.insert(0, 'src')\nimport app.paths\n"
                "sys.path.insert(0, 'src/modules/spark')\n"
                "from types import SimpleNamespace\nimport threading\n"
                "from unittest.mock import Mock, patch\nimport requests\n"
                "requests.sessions.Session.request = Mock(side_effect=AssertionError('Unexpected network request'))\n"
                "from spark_backend import runtime, scheduler, http_im\n"
                "from spark_backend.utils import TrueString\n"
                "runtime.active_account_id = 'account-a'\n"
                "runtime.driver = runtime.douyin = None\nruntime.init = False\n"
                "runtime.login_pending = None\n"
                + textwrap.dedent(body))
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, env=environment,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_account_changed_while_queued_is_rejected_before_content_generation(self):
        self.run_isolated("""
            task = {'account_id': 'account-a', 'name': 'friend', 'send_type': 'both',
                    'msg': 'hello', 'sticker_src': 'offline-sticker'}
            queued = threading.Event()
            result = {}
            def deliver():
                queued.set()
                result['out'] = scheduler.deliver_task(task)
            with patch.object(scheduler, 'pick_message_content') as generate, \
                    patch.object(scheduler, 'send_text_message') as send:
                with runtime.account_lock:
                    worker = threading.Thread(target=deliver, daemon=True)
                    worker.start()
                    assert queued.wait(2), 'worker did not queue'
                    runtime.active_account_id = 'account-b'
                worker.join(3)
                assert not worker.is_alive(), 'delivery stayed blocked'
                assert result['out'] == (False, '账号已切换，未执行', ''), result
                generate.assert_not_called()
                send.assert_not_called()
                assert 'last_generated_text' not in task, task
        """)

    def test_account_switch_waits_until_text_and_sticker_are_both_finished(self):
        self.run_isolated("""
            task = {'account_id': 'account-a', 'name': 'friend', 'sec_uid': 'target-id',
                    'send_type': 'both', 'msg': 'hello', 'sticker_src': 'offline-sticker'}
            text_sent, switch_attempted, switched = (threading.Event() for _ in range(3))
            phases, result, errors = [], {}, []
            driver = Mock()
            driver.window_handles = ['chat-tab']
            def text_send(*args, **kwargs):
                phases.append(('text', runtime.active_account_id))
                text_sent.set()
                return TrueString(True, 'OK')
            def between_parts(_seconds):
                assert switch_attempted.wait(2), 'switch thread did not start'
                assert not switched.is_set(), 'account switched between message parts'
            def sticker_send(*args, **kwargs):
                phases.append(('sticker', runtime.active_account_id))
                assert not switched.is_set(), 'account switched before sticker delivery'
                return TrueString(True, 'OK')
            sender = SimpleNamespace(driver=driver, _io_lock=threading.RLock(),
                Send_Frinder=Mock(side_effect=text_send), Send_Sticker=Mock(side_effect=sticker_send))
            runtime.driver, runtime.douyin, runtime.init = driver, sender, True
            runtime.browser_account_id = 'account-a'
            def switch_account():
                if not text_sent.wait(2):
                    errors.append('text was never sent')
                    return
                switch_attempted.set()
                with runtime.account_lock:
                    runtime.active_account_id = 'account-b'
                    switched.set()
            def deliver():
                try:
                    result['out'] = scheduler.deliver_task(task)
                except BaseException as exc:
                    errors.append(repr(exc))
            with patch.object(scheduler, 'pick_message_content', return_value='hello'), \
                    patch.object(scheduler.time, 'sleep', side_effect=between_parts), \
                    patch.object(http_im, 'send_text') as http_send:
                switcher = threading.Thread(target=switch_account, daemon=True)
                worker = threading.Thread(target=deliver, daemon=True)
                switcher.start()
                worker.start()
                worker.join(4)
                switcher.join(4)
                assert not worker.is_alive(), 'nested sender account lock deadlocked'
                assert not switcher.is_alive(), 'account switch was not released'
                assert not errors, errors
                assert result['out'] == (True, None, 'hello + [表情包]'), result
                assert phases == [('text', 'account-a'), ('sticker', 'account-a')], phases
                assert switched.is_set() and runtime.active_account_id == 'account-b'
                sender.Send_Frinder.assert_called_once()
                sender.Send_Sticker.assert_called_once()
                http_send.assert_not_called()
        """)

    def test_text_delivery_can_reenter_real_account_lock_without_deadlock(self):
        self.run_isolated("""
            task = {'account_id': 'account-a', 'name': 'friend', 'sec_uid': 'target-id',
                    'send_type': 'text', 'msg': 'hello'}
            result = {}
            def deliver():
                with runtime.account_lock:
                    result['out'] = scheduler.deliver_task(task)
            with patch.object(scheduler, 'pick_message_content', return_value='hello'), \
                    patch.object(http_im, 'send_text', return_value=TrueString(True, 'OK')) as send:
                worker = threading.Thread(target=deliver, daemon=True)
                worker.start()
                worker.join(3)
                assert not worker.is_alive(), 'nested account locks deadlocked'
                assert result['out'] == (True, None, 'hello'), result
                send.assert_called_once_with('account-a', 'friend', 'target-id', 'hello')
        """)


if __name__ == "__main__":
    unittest.main()
