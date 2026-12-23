"""Batch sends stop when the existing failure limit pauses tasks (fully offline)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SparkBatchPauseTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-batch-pause-") as temporary:
            environment = os.environ.copy()
            for key in ("DOUYIN_CHAT_DATA_DIR", "SPARK_HOME"):
                environment.pop(key, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = (
                "import sys; sys.path.insert(0, 'src')\nimport app.paths\n"
                "sys.path.insert(0, 'src/modules/spark')\n"
                "from unittest.mock import Mock, patch\nimport requests\n"
                "requests.sessions.Session.request = Mock(side_effect=AssertionError('Unexpected network request'))\n"
                "import spark_main as service\nfrom spark_backend import progress\n"
                "service.scheduled_tasks.clear()\n"
                "service.risk_state.update(paused=False, pause_reason='', consecutive_failures=0)\n"
                "service.config['max_consecutive_failures'] = 3\n"
                + textwrap.dedent(body))
            result = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=ROOT,
                                    env=environment, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_failure_limit_stops_after_six_successes_and_three_failures(self):
        self.run_isolated("""
            task_ids = [f'task-{index}' for index in range(21)]
            service.scheduled_tasks.update({key: {'name': key} for key in task_ids})
            outcomes = [(True, None, '早')] * 6 + [(False, 'status_code=8610', '早')] * 15
            progress.begin('batch', len(task_ids))
            with patch.object(service, 'deliver_task', side_effect=outcomes) as send, \
                    patch.object(service.time, 'sleep') as sleep, \
                    patch.object(service, 'save_tasks'):
                service._batch_send_worker(task_ids)
            state = progress.snapshot()
            assert send.call_count == 9, send.call_count
            assert sleep.call_count == 8, sleep.call_count
            assert state['done'] == 9 and state['ok'] == 6 and state['fail'] == 3, state
            assert len(state['detail']) == 9 and not state['running'], state
            assert '风控暂停' in state['message'] and '还剩 12 个未执行' in state['message'], state
            assert service.risk_state['paused'] and service.risk_state['consecutive_failures'] == 3
            assert 'last_run_at' not in service.scheduled_tasks[task_ids[9]]
        """)

    def test_already_paused_batch_does_not_send_or_count_pending_tasks(self):
        self.run_isolated("""
            service.scheduled_tasks.update({str(i): {'name': str(i)} for i in range(3)})
            service.risk_state.update(paused=True, pause_reason='连续失败，已暂停')
            progress.begin('batch', 3)
            with patch.object(service, 'deliver_task') as send, \
                    patch.object(service.time, 'sleep') as sleep, \
                    patch.object(service, 'save_tasks'):
                service._batch_send_worker(['0', '1', '2'])
            state = progress.snapshot()
            send.assert_not_called()
            sleep.assert_not_called()
            assert (state['done'], state['ok'], state['fail']) == (0, 0, 0), state
            assert '连续失败，已暂停' in state['message'] and '还剩 3 个未执行' in state['message'], state
        """)

    def test_pause_during_interval_stops_before_the_next_task(self):
        self.run_isolated("""
            service.scheduled_tasks.update({str(i): {'name': str(i)} for i in range(3)})
            def pause_during_sleep(_seconds):
                service.risk_state.update(paused=True, pause_reason='其他发送任务触发暂停')
            progress.begin('batch', 3)
            with patch.object(service, 'deliver_task', return_value=(True, None, '早')) as send, \
                    patch.object(service.time, 'sleep', side_effect=pause_during_sleep) as sleep, \
                    patch.object(service, 'save_tasks'):
                service._batch_send_worker(['0', '1', '2'])
            state = progress.snapshot()
            assert send.call_count == sleep.call_count == 1
            assert (state['done'], state['ok'], state['fail']) == (1, 1, 0), state
            assert '还剩 2 个未执行' in state['message'], state
        """)

    def test_missing_task_counts_once_when_the_user_cancels_next_send(self):
        self.run_isolated("""
            service.scheduled_tasks.update({'real': {'name': 'real'}, 'pending': {'name': 'pending'}})
            def send_and_cancel(*args, **kwargs):
                progress.request_cancel()
                return True, None, '早'
            progress.begin('batch', 3)
            with patch.object(service, 'deliver_task', side_effect=send_and_cancel) as send, \
                    patch.object(service.time, 'sleep') as sleep, \
                    patch.object(service, 'save_tasks'):
                service._batch_send_worker(['missing', 'real', 'pending'])
            state = progress.snapshot()
            assert send.call_count == 1
            sleep.assert_not_called()
            assert (state['done'], state['ok'], state['fail']) == (2, 1, 1), state
            assert '已手动停止，还剩 1 个未发送' in state['message'], state
            assert 'last_run_at' not in service.scheduled_tasks['pending']
        """)

    def test_normal_completion_keeps_existing_success_summary(self):
        self.run_isolated("""
            service.scheduled_tasks.update({str(i): {'name': str(i)} for i in range(2)})
            progress.begin('batch', 2)
            with patch.object(service, 'deliver_task', return_value=(True, None, '早')) as send, \
                    patch.object(service.time, 'sleep') as sleep, \
                    patch.object(service, 'save_tasks'):
                service._batch_send_worker(['0', '1'])
            state = progress.snapshot()
            assert send.call_count == 2 and sleep.call_count == 1
            assert (state['done'], state['ok'], state['fail']) == (2, 2, 0), state
            assert state['message'] == '批量执行完成：成功 2 个，失败 0 个', state
        """)

    def test_scheduled_send_rechecks_pause_after_jitter(self):
        self.run_isolated("""
            from spark_backend import scheduler
            scheduler.scheduled_tasks['delayed'] = {'name': 'delayed'}
            scheduler.config['task_jitter_minutes'] = 1
            def pause_during_jitter(_seconds):
                scheduler.risk_state['paused'] = True
            with patch.object(scheduler.random, 'randint', return_value=5), \
                    patch.object(scheduler.time, 'sleep', side_effect=pause_during_jitter) as sleep, \
                    patch.object(scheduler, 'deliver_task') as send, \
                    patch.object(scheduler, 'record_send_failure') as failed, \
                    patch.object(scheduler, 'record_send_success') as succeeded:
                scheduler.execute_task_send('delayed')
            sleep.assert_called_once_with(5)
            send.assert_not_called()
            failed.assert_not_called()
            succeeded.assert_not_called()
            assert scheduler.scheduled_tasks['delayed']['last_jitter_seconds'] == 5
            assert scheduler.scheduled_tasks['delayed']['last_result'] == '已暂停'
        """)

    def test_queued_scheduled_send_rechecks_pause_after_acquiring_send_lock(self):
        self.run_isolated("""
            import threading
            from spark_backend import scheduler
            scheduler.scheduled_tasks['queued'] = {'name': 'queued'}
            scheduler.config['task_jitter_minutes'] = 0
            waiting = threading.Event()
            gate = threading.Lock()
            class ObservedLock:
                def __enter__(self):
                    waiting.set()
                    gate.acquire()
                def __exit__(self, *exc):
                    gate.release()
            gate.acquire()
            with patch.object(scheduler, '_scheduled_send_lock', ObservedLock()), \
                    patch.object(scheduler, 'deliver_task') as send, \
                    patch.object(scheduler, 'record_send_failure') as failed, \
                    patch.object(scheduler, 'record_send_success') as succeeded:
                worker = threading.Thread(target=scheduler.execute_task_send, args=('queued',), daemon=True)
                worker.start()
                try:
                    assert waiting.wait(3), 'Task did not reach the send queue'
                    scheduler.risk_state['paused'] = True
                finally:
                    gate.release()
                    worker.join(timeout=3)
                assert not worker.is_alive(), 'Scheduled task did not finish'
            send.assert_not_called()
            failed.assert_not_called()
            succeeded.assert_not_called()
            assert scheduler.scheduled_tasks['queued']['last_result'] == '已暂停'
        """)

    def test_scheduled_send_skips_task_removed_replaced_or_switched_while_waiting(self):
        self.run_isolated("""
            from spark_backend import scheduler
            scheduler.config['task_jitter_minutes'] = 1
            for change in ('removed', 'replaced', 'account-switched'):
                task = {'name': 'delayed', 'account_id': 'original-account'}
                scheduler.scheduled_tasks['delayed'] = task
                scheduler.runtime.active_account_id = 'original-account'
                def change_while_waiting(_seconds):
                    if change == 'removed':
                        scheduler.scheduled_tasks.pop('delayed')
                    elif change == 'replaced':
                        scheduler.scheduled_tasks['delayed'] = {'name': 'replacement'}
                    else:
                        scheduler.runtime.active_account_id = 'another-account'
                with patch.object(scheduler.random, 'randint', return_value=5), \
                        patch.object(scheduler.time, 'sleep', side_effect=change_while_waiting), \
                        patch.object(scheduler, 'deliver_task') as send, \
                        patch.object(scheduler, 'record_send_failure') as failed, \
                        patch.object(scheduler, 'record_send_success') as succeeded:
                    scheduler.execute_task_send('delayed')
                send.assert_not_called()
                failed.assert_not_called()
                succeeded.assert_not_called()
                assert '未执行' in task['last_result'], (change, task)
                if change == 'replaced':
                    assert scheduler.scheduled_tasks['delayed'] == {'name': 'replacement'}
        """)


if __name__ == "__main__":
    unittest.main()
