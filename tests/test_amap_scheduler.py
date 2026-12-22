"""Small real-thread lifecycle checks for the Amap daily scheduler."""
from datetime import datetime
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.amap import scheduler


class AmapSchedulerTests(unittest.TestCase):
    def make_scheduler(self, service, interval=3600):
        runner = scheduler.DailyScheduler(service=service, interval=interval)
        self.addCleanup(runner.stop)
        return runner

    def test_tick_passes_current_time_to_service_without_reinterpreting_it(self):
        service = Mock()
        service.trigger_due.return_value = True
        runner = self.make_scheduler(service)
        current = datetime(2026, 12, 3, 9, 30)
        self.assertTrue(runner.tick(current))
        service.trigger_due.assert_called_once_with(current)

    def test_stop_without_start_is_safe_and_does_not_create_thread(self):
        service = Mock()
        runner = self.make_scheduler(service)
        runner.stop()
        runner.stop()
        self.assertIsNone(runner._thread)
        service.trigger_due.assert_not_called()

    def test_repeated_start_uses_one_thread_and_stop_wakes_long_interval(self):
        called = threading.Event()
        service = Mock()
        service.trigger_due.side_effect = lambda current=None: called.set()
        runner = self.make_scheduler(service)
        runner.start()
        self.assertTrue(called.wait(2))
        original = runner._thread
        runner.start()
        self.assertIs(runner._thread, original)
        runner.stop()
        self.assertFalse(original.is_alive())
        self.assertEqual(service.trigger_due.call_count, 1)

    def test_start_after_stop_creates_one_new_worker_and_leaves_no_old_worker(self):
        called = threading.Event()
        service = Mock()
        service.trigger_due.side_effect = lambda current=None: called.set()
        runner = self.make_scheduler(service)
        runner.start()
        self.assertTrue(called.wait(2))
        old = runner._thread
        runner.stop()
        self.assertFalse(old.is_alive())
        called.clear()
        runner.start()
        self.assertTrue(called.wait(2))
        new = runner._thread
        self.assertIsNot(new, old)
        runner.stop()
        self.assertFalse(new.is_alive())
        self.assertFalse(old.is_alive())
        self.assertEqual(service.trigger_due.call_count, 2)

    def test_exception_does_not_kill_loop_or_log_transport_credentials(self):
        second = threading.Event()
        service = Mock()
        def triggered(current=None):
            if service.trigger_due.call_count == 1:
                raise RuntimeError("synthetic-private-cookie-secret")
            second.set()
        service.trigger_due.side_effect = triggered
        runner = self.make_scheduler(service, interval=0.01)
        with self.assertLogs(scheduler._LOG, level="WARNING") as logs:
            runner.start()
            self.assertTrue(second.wait(2))
            runner.stop()
        self.assertNotIn("synthetic-private-cookie-secret", " ".join(logs.output))
        self.assertGreaterEqual(service.trigger_due.call_count, 2)
        self.assertFalse(runner._thread.is_alive())

    def test_concurrent_start_calls_do_not_spawn_multiple_scheduler_loops(self):
        called = threading.Event()
        service = Mock()
        service.trigger_due.side_effect = lambda current=None: called.set()
        runner = self.make_scheduler(service)
        gate = threading.Barrier(8)
        def start():
            gate.wait(2)
            runner.start()
        starters = [threading.Thread(target=start) for _ in range(8)]
        for thread in starters:
            thread.start()
        for thread in starters:
            thread.join(2)
        self.assertTrue(called.wait(2))
        self.assertTrue(all(not thread.is_alive() for thread in starters))
        worker = runner._thread
        runner.stop()
        self.assertFalse(worker.is_alive())
        self.assertEqual(service.trigger_due.call_count, 1)

    def test_start_during_inflight_stop_does_not_leak_a_second_thread(self):
        started, release = threading.Event(), threading.Event()
        service = Mock()
        def blocked_tick(current=None):
            started.set()
            if not release.wait(4):
                raise RuntimeError("test release timed out")
        service.trigger_due.side_effect = blocked_tick
        runner = self.make_scheduler(service)
        runner.start()
        self.assertTrue(started.wait(2))
        original = runner._thread
        stopper = threading.Thread(target=runner.stop)
        stopper.start()
        try:
            self.assertTrue(runner._stop.wait(1))
            runner.start()
            self.assertIs(runner._thread, original)
        finally:
            release.set()
            stopper.join(3)
            runner.stop()
        self.assertFalse(stopper.is_alive())
        self.assertFalse(original.is_alive())
        self.assertEqual(service.trigger_due.call_count, 1)


if __name__ == "__main__":
    unittest.main()
