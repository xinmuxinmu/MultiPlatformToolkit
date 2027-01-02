"""提现后台守候、取消及真实结果；模拟时钟与接口，不发起真实提现。"""
import copy
import sys
import tempfile
import threading
import time
import time as real_time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import core, kugou_withdraw as withdraw


class FakeClock:
    def __init__(self):
        self.now = datetime(2027, 1, 2, 5, 47, tzinfo=timezone.utc).timestamp()
        self.elapsed = 0.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.now += seconds
        self.elapsed += seconds

    gmtime = staticmethod(real_time.gmtime)
    strftime = staticmethod(real_time.strftime)


class FakeEvent:
    def __init__(self, clock, cancel_after=None):
        self.clock = clock
        self.cancel_after = cancel_after
        self.stopped = False
        self.waits = []

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.waits.append(seconds)
        if self.cancel_after is not None:
            seconds = min(seconds, max(0.0, self.cancel_after - self.clock.elapsed))
        self.clock.sleep(seconds)
        if self.cancel_after is not None and self.clock.elapsed >= self.cancel_after:
            self.set()
        return self.stopped


class WithdrawGuardTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.config = {"accounts": "测试#offline-token#123#o_offline#昵称",
                       "guard_enabled": True, "only_levels": "10000"}
        self.levels = {"list": [{"coins": 10000}], "day_apply_count": 0,
                       "max_apply_count": 1}
        for name in ("_LOG", "_STOP_EVENT", "_PROGRESS", "_RUN_DEADLINE", "_RAW_ACCOUNTS", "ACC", "TIME_OFFSET"):
            p = patch.object(withdraw, name, 0 if name == "TIME_OFFSET" else getattr(withdraw, name))
            p.start()
            self.addCleanup(p.stop)
        old_cfg = copy.deepcopy(withdraw.CFG)
        self.addCleanup(lambda: (withdraw.CFG.clear(), withdraw.CFG.update(old_cfg)))
        patches = [
            patch.object(withdraw, "time", self.clock),
            patch.object(withdraw, "sync_server_time", return_value=(0, 0, self.levels)),
            patch.object(withdraw, "log_time_sync"),
            patch.object(withdraw, "get_balance", return_value=20000),
            patch.object(withdraw, "_drop_conn"),
            patch("urllib.request.urlopen", side_effect=AssertionError("offline test attempted HTTP")),
            patch("http.client.HTTPSConnection.connect", side_effect=AssertionError("offline test attempted HTTP")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_distant_window_remains_running_then_submits_at_next_window(self):
        target = withdraw.next_open_ts()
        self.assertGreater(target - self.clock.now, 300)
        event = FakeEvent(self.clock)
        progress = []
        shots = []

        def fire(open_ts, balance=None):
            shots.append((self.clock.now, open_ts))
            self.clock.sleep(max(0, open_ts - self.clock.now))
            return withdraw._withdraw_result(1, 10000, "申请受理")

        def report(value):
            progress.append(value)
            if value["waiting"]:
                self.assertEqual(shots, [])

        with patch.object(withdraw, "timed_fire", side_effect=fire), \
                patch.object(withdraw, "immediate_fire", side_effect=AssertionError("unexpected immediate request")):
            result = withdraw.run(self.config, lambda _: None, stop_event=event, progress=report)
        self.assertTrue(result["ok"])
        self.assertEqual(len(shots), 1)
        self.assertEqual(shots[0][1], target)
        self.assertAlmostEqual(shots[0][0], target - withdraw.CFG["prep_before_fire"])
        self.assertGreater(sum(event.waits), 300)
        self.assertTrue(any(row["phase"] == "waiting" for row in progress))
        self.assertIn("2027-01-02T16:00:00+08:00", [row["next_open"] for row in progress])
        self.assertIn("到账未核验", result["summary"])
        self.assertFalse(result["payout_verified"])

    def test_disabled_guard_returns_pending_instead_of_false_success(self):
        config = {**self.config, "guard_enabled": False}
        with patch.object(withdraw, "timed_fire") as fire:
            result = withdraw.run(config, lambda _: None, stop_event=FakeEvent(self.clock))
        fire.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "pending")
        self.assertEqual(result["accounts"][0]["status"], "waiting")
        self.assertIn("未新增", result["summary"])

    def test_stop_interrupts_long_wait_without_firing(self):
        event = FakeEvent(self.clock, cancel_after=45)
        with patch.object(withdraw, "timed_fire") as fire, \
                patch.object(withdraw, "apply_withdraw") as apply:
            result = withdraw.run(self.config, lambda _: None, stop_event=event)
        fire.assert_not_called()
        apply.assert_not_called()
        self.assertEqual(self.clock.elapsed, 45)
        self.assertEqual(result["phase"], "stopped")
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["accounts"][0]["status"], "stopped")
        self.assertIn("已停止后台守候", result["accounts"][0]["reason"])
        self.assertGreater(result["accounts"][0]["next_open_ts"], self.clock.now)

    def test_guard_hours_expires_without_firing_or_marking_success(self):
        event = FakeEvent(self.clock)
        with patch.object(withdraw, "timed_fire") as fire:
            result = withdraw.run({**self.config, "guard_hours": 0.01}, lambda _: None, stop_event=event)
        fire.assert_not_called()
        self.assertAlmostEqual(self.clock.elapsed, 36)
        self.assertEqual(result["phase"], "expired")
        self.assertTrue(result["guard_expired"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["accounts"][0]["status"], "pending")
        self.assertIn("已达到守候时限", result["accounts"][0]["reason"])
        self.assertGreater(result["accounts"][0]["next_open_ts"], self.clock.now)

    def test_logs_are_not_evidence_of_submitted_withdrawal(self):
        logs = []

        def no_result(**kwargs):
            withdraw.log("上次提现成功不代表本次结果")
            return None

        with patch.object(withdraw, "do_withdraw_all", side_effect=no_result):
            result = withdraw.run(self.config, logs.append)
        self.assertFalse(result["ok"])
        self.assertEqual(result["accounts"][0]["applied"], 0)
        self.assertEqual(result["phase"], "failed")

    def test_daily_quota_does_not_send_and_waits_until_next_day(self):
        self.levels["day_apply_count"] = 1
        progress = []
        with patch.object(withdraw, "apply_withdraw") as apply:
            result = withdraw.run(self.config, lambda _: None, stop_event=FakeEvent(self.clock, 1),
                                  progress=progress.append)
        apply.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["accounts"][0]["status"], "stopped")
        self.assertIn("今日提现次数已用满", result["accounts"][0]["reason"])
        self.assertIn("已停止后台守候", result["accounts"][0]["reason"])
        self.assertIn("2027-01-03T00:00:00+08:00", [row["next_open"] for row in progress])

    def test_stop_after_an_accepted_application_retains_confirmed_application(self):
        with patch.object(withdraw, "do_withdraw_all",
                          return_value=withdraw._withdraw_result(1, 10000, "申请受理")):
            result = withdraw.run({**self.config, "stop_after_success": False}, lambda _: None,
                                  stop_event=FakeEvent(self.clock, 1))
        self.assertEqual(result["phase"], "stopped")
        self.assertEqual(result["accounts"][0]["applied"], 1)
        self.assertEqual(result["accounts"][0]["coins"], 10000)
        self.assertTrue(result["accounts"][0]["ok"])
        self.assertTrue(result["ok"])
        self.assertIn("受理 1 笔", result["summary"])

    def test_selected_levels_and_stop_after_success_are_preserved(self):
        config = {**self.config, "only_levels": "50000,10000", "stop_after_success": False,
                  "guard_enabled": False, "lanes": 2}
        with patch.object(withdraw, "do_withdraw_all", return_value=withdraw._withdraw_result(1, 50000, "受理")):
            result = withdraw.run(config, lambda _: None)
        self.assertEqual(withdraw.CFG["only_levels"], [50000, 10000])
        self.assertEqual(withdraw.CFG["volley"], [(0, [50000, 10000])])
        self.assertEqual(withdraw.CFG["lanes"], 2)
        self.assertFalse(withdraw.CFG["stop_after_success"])
        self.assertTrue(result["ok"])
        self.assertEqual(config["accounts"], self.config["accounts"])

    def test_pre_open_zero_is_preserved_and_expiry_is_checked_before_send(self):
        withdraw._apply_config({**self.config, "pre_open_seconds": 0})
        self.assertEqual(withdraw.CFG["pre_open_seconds"], 0)
        withdraw._RUN_DEADLINE = self.clock.monotonic()
        with patch.object(withdraw, "api_burst") as request:
            with self.assertRaises(withdraw.WithdrawExpired):
                withdraw.apply_withdraw({"coins": 10000})
        request.assert_not_called()

    def test_cancel_is_checked_before_apply_and_before_retry(self):
        event = FakeEvent(self.clock)
        withdraw._STOP_EVENT = event
        event.set()
        with patch.object(withdraw, "api_burst") as request:
            with self.assertRaises(withdraw.WithdrawCancelled):
                withdraw.apply_withdraw({"coins": 10000})
        request.assert_not_called()
        event.stopped = False

        def failed_send(*args):
            event.set()
            raise TimeoutError("offline timeout")

        with patch.object(withdraw, "_send", side_effect=failed_send) as send:
            with self.assertRaises(withdraw.WithdrawCancelled):
                withdraw.api_burst("/youth/v1/withdraw/apply", data={"coins": 10000})
        self.assertEqual(send.call_count, 1)


class GuardTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="guard_core_")
        self.addCleanup(self.temp.cleanup)
        for name in ("CONFIG_PATH", "STATE_PATH"):
            p = patch.object(core, name, Path(self.temp.name) / (name + ".json"))
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(core, "TASKS", {pid: core.Task() for pid in core.PLATFORM_IDS})
        p.start()
        self.addCleanup(p.stop)

    def test_guard_stop_progress_refresh_and_other_platform_are_independent(self):
        ready = threading.Event()
        quick_done = threading.Event()
        status = Mock(side_effect=AssertionError("running guard must not reenter status globals"))

        def run_guard(config, log, stop_event=None, progress=None):
            progress({"phase": "waiting", "message": "等待16点", "waiting": True,
                      "next_open": "2027-01-02T16:00:00+08:00"})
            ready.set()
            stop_event.wait(3)
            return {"ok": False, "phase": "stopped", "summary": "已停止；未新增提现"}

        def run_quick(config, log):
            quick_done.set()
            return {"ok": True, "summary": "其他平台已完成"}

        guard = SimpleNamespace(SUPPORTS_STOP=True, run=run_guard, status=status)
        quick = SimpleNamespace(run=run_quick)
        adapters = lambda pid: guard if pid == "kugou_withdraw" else quick
        with patch.object(core, "adapter", side_effect=adapters), \
                patch.object(core, "load_config", return_value={}), \
                patch.object(core, "has_credentials", return_value=True):
            result = core.start_all(["kugou_withdraw", "kkidc"])
            self.assertEqual(result["started"], ["kugou_withdraw", "kkidc"])
            self.assertTrue(ready.wait(1))
            self.assertTrue(quick_done.wait(1))
            task = core.task("kugou_withdraw")
            self.assertTrue(task.snapshot()["running"])
            self.assertTrue(task.snapshot()["waiting"])
            self.assertEqual(task.snapshot()["phase"], "waiting")
            refreshed = core.refresh("kugou_withdraw")
            self.assertTrue(refreshed["cached"])
            self.assertTrue(refreshed["refresh_deferred"])
            self.assertEqual(refreshed["state"]["phase"], "waiting")
            status.assert_not_called()
            self.assertTrue(core._refresh_lock.acquire(blocking=False))
            core._refresh_lock.release()
            self.assertTrue(core.stop("kugou_withdraw"))
            deadline = time.monotonic() + 2
            while not task.snapshot()["done"] and time.monotonic() < deadline:
                time.sleep(0.005)
        snap = task.snapshot()
        self.assertTrue(snap["done"])
        self.assertFalse(snap["running"])
        self.assertFalse(snap["waiting"])
        self.assertEqual(snap["phase"], "stopped")
        self.assertFalse(snap["summary"]["ok"])
        self.assertEqual(core.load_state("kugou_withdraw")["phase"], "stopped")
        self.assertFalse(task.stop())

    def test_guard_settings_persist_without_replacing_credentials_or_level_choice(self):
        core.save_config("kugou_withdraw", {"accounts": "saved-token", "only_levels": "50000",
                                               "stop_after_success": False})
        core.save_config("kugou_withdraw", {"accounts": "", "guard_enabled": False,
                                               "guard_hours": "2.5", "guard_poll_seconds": 10})
        config = core.load_config("kugou_withdraw")
        self.assertEqual(config["accounts"], "saved-token")
        self.assertEqual(config["only_levels"], "50000")
        self.assertFalse(config["stop_after_success"])
        self.assertFalse(config["guard_enabled"])
        self.assertEqual(float(config["guard_hours"]), 2.5)
        self.assertEqual(config["guard_poll_seconds"], 10)

    def test_refresh_started_first_finishes_before_adapter_run_enters(self):
        status_entered = threading.Event()
        release_status = threading.Event()
        run_entered = threading.Event()
        errors = []

        def status(config, log):
            status_entered.set()
            release_status.wait(2)
            return {"accounts": []}

        def run(config, log, **kwargs):
            run_entered.set()
            return {"ok": False, "summary": "未发起提现"}

        adapter = SimpleNamespace(SUPPORTS_STOP=True, status=status, run=run)

        def refresh():
            try:
                core.refresh("kugou_withdraw")
            except Exception as exc:
                errors.append(exc)

        with patch.object(core, "adapter", return_value=adapter), \
                patch.object(core, "load_config", return_value={}):
            thread = threading.Thread(target=refresh)
            thread.start()
            try:
                self.assertTrue(status_entered.wait(1))
                task = core.task("kugou_withdraw")
                self.assertTrue(task.start("kugou_withdraw", {}))
                self.assertFalse(run_entered.wait(0.03))
            finally:
                release_status.set()
                thread.join(2)
            self.assertTrue(run_entered.wait(1))
            deadline = time.monotonic() + 2
            while not task.snapshot()["done"] and time.monotonic() < deadline:
                time.sleep(0.005)
        self.assertEqual(errors, [])
        self.assertTrue(task.snapshot()["done"])


if __name__ == "__main__":
    unittest.main()
