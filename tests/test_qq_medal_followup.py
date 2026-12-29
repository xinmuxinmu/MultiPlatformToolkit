"""定时主任务与后续复核，使用隔离状态、模拟时钟和假音乐服务。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import core, farm_actions, medal_followup, routes, scheduler
from test_qq_farm_actions import FakeFarm, URL, free_flower_item


def task(kind="page_browsed", key="new", **fields):
    return {"TaskID": key, "TaskType": kind, "AchievedTimes": 0, "TotalTimes": 1,
            "NeedReportCondition": 1, "Title": "免费任务", "Status": 0,
            "ExtInfoStr": "private-proof", "BtnJumpURL": "https://y.qq.com/?a=private-link", **fields}


def flower(**fields):
    return task(farm_actions.FARM_TASK_TYPE, "flower", TotalTimes=3, BtnJumpURL=URL, **fields)


def completed(row):
    return {**row, "Status": 2, "AchievedTimes": row["TotalTimes"]}


class ScheduledReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.start_time = self.now = datetime(2026, 12, 29, 9, 30, tzinfo=scheduler.SHANGHAI)
        self.config = {**core.DEFAULT_MUSIC, "cookie": "private-cookie", "schedule_enabled": True,
                       "sign_enable": False, "moneytree_enable": False, "card_pool_enable": False,
                       "lottery_enable": False, "family_enable": False, "redpack_enable": False,
                       "medal_selected_ids": ["selected-singer"], "farm_rewards_enable": False}
        self.job = core.Task()
        self.subject = self.make_scheduler()
        self.client = Mock()
        self.client.medals.side_effect = lambda: [{"id": "selected-singer", "name": "所选歌手"},
                                                 {"id": "other-singer", "name": "其他歌手"}]
        self.client.medal_status.return_value = {"signed": True}
        self.client.report_task.return_value = (False, 10014)
        self.client.extra_tasks.return_value = []
        self.listen = task("listen_song", "private-listen-id", TotalTimes=6)
        self.client.task_list.return_value = [self.listen]
        self.client.grow_free_fan_flowers.return_value = {
            "ok": True, "harvested": 0, "stop_reason": "暂无普通种子"}
        self.constructor = self.enterContext(patch.object(core, "MusicClient", return_value=self.client))
        self.enterContext(patch.object(core.Task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}))
        self.enterContext(patch.object(core.Task, '_run_luckgod', return_value={'state': 'completed'}))
        self.enterContext(patch.object(core.Task, '_run_golden_egg', return_value={
            'state': 'already_signed', 'changed': False, 'verified': True}))
        self.enterContext(patch.object(core, "STATE_PATH", self.root / "state.json"))
        self.enterContext(patch.object(core, "load_music", side_effect=lambda: deepcopy(self.config)))
        self.enterContext(patch.object(scheduler, "_SCHEDULER", self.subject))

    def make_scheduler(self, job=None):
        return scheduler.DailyScheduler(config_loader=lambda: deepcopy(self.config), task=job or self.job,
                                        record_dir=self.root / "runs", clock=lambda: self.now)

    def record(self):
        return self.subject._read_record(self.root / "runs" / "2026-12-29.json")

    def run_primary(self, rows=None):
        if rows is not None:
            self.client.task_list.return_value = rows
        with patch.object(core.threading, "Thread") as thread:
            self.assertTrue(self.subject.tick())
            self.assertEqual(self.record()["status"], "started")
            queued = thread.call_args.kwargs
            self.assertTrue(self.job.running)
        queued["target"](*queued["args"])
        self.assertTrue(self.job.done)
        self.assertFalse(self.job.running)
        self.assertEqual(self.record()["status"], "finished")
        self.client.reset_mock()
        self.constructor.reset_mock()

    def check_at(self, minutes, subject=None):
        self.now = self.start_time + timedelta(minutes=minutes)
        self.assertFalse((subject or self.subject).tick())
        return self.record()["review"]

    def test_delayed_client_completion_is_read_only_and_stops_early_after_restart(self):
        self.run_primary([self.listen, task("buy_product_singer", "paid")])
        first = self.record()
        self.assertEqual(first["result"]["fail"], 0)
        self.assertEqual(self.job.summary["medal"]["medals"][0]["tasks"][0]["capability"], "manual")
        self.assertEqual(first["review"]["next_at"][11:16], "09:32")
        public = routes.schedule_status()
        self.assertIn("下次复核 09:32", public["message"])
        self.assertNotIn("_plan", str(public))
        self.assertNotIn("_source", str(public))
        self.assertNotIn(self.job.run_id, str(public))
        for secret in ("private-", "y.qq.com", "selected-singer", "其他歌手", "所选歌手"):
            self.assertNotIn(secret, json.dumps(first, ensure_ascii=False))
        original = deepcopy(self.job.summary), deepcopy(self.job.logs), core.load_state()
        self.check_at(1.99)
        self.constructor.assert_not_called()
        self.client.task_list.return_value = [completed(self.listen), task("buy_product_singer", "paid")]
        second = self.check_at(2, self.make_scheduler(core.Task()))
        self.assertEqual(self.client.mock_calls, [call.medals(), call.task_list("selected-singer")])
        self.assertEqual(second["status"], "finished")
        self.assertNotIn("next_at", second)
        self.assertEqual([second[k] for k in ("done", "total", "nonpaid_done", "nonpaid_total", "confirmed")],
                         [1, 2, 1, 1, 0])
        self.assertEqual(self.record()["result"], first["result"])
        self.assertEqual(original, (self.job.summary, self.job.logs, core.load_state()))
        self.assertIn("复核勋章 1/2，非付费 1/1", routes.schedule_status()["message"])
        self.assertEqual(routes.schedule_status()["progress"]["done"], 1)
        manual = core.load_state()
        manual["medal"]["at"] += 1
        core.save_state(manual)
        self.assertIsNone(routes.schedule_status()["progress"])
        self.check_at(180)
        self.assertEqual(self.client.task_list.call_count, 1)

    def test_three_checks_have_no_game_draw_ad_or_failed_request_replay(self):
        fields = [self.listen, task("watch_ads_new", "ad"), task("mp_reward_light", "promote"),
                  task("ai_sing_singer", "sing"), task("share_song", "share"),
                  task("medal_card_draw_card", "card"), task("mini_game_singer", "game"),
                  task("page_browsed", "old"), task("buy_foo", "paid")]
        self.client.report_share.return_value = (False, 10014)
        self.run_primary(fields)
        for minute in (2, 2, 20, 30, 31, 179, 180, 240):
            result = self.check_at(minute)
        self.assertEqual(result["checks"], 3)
        self.assertEqual(result["status"], "finished")
        self.assertEqual(self.client.mock_calls, [call.medals(), call.task_list("selected-singer")] * 3)

    def test_only_new_or_unlocked_real_visits_and_once_per_id(self):
        wait = task(key="unlock", BtnState=1)
        old = task(key="already-tried")
        self.run_primary([old, wait, self.listen])
        unlocked = task(key="unlock")
        opened = task(key="opening")
        rows = [old, unlocked, opened, self.listen, task(key=""), task(key="vip", SuperBoxOnly=True),
                task(key="missing", NeedReportCondition=False), task(key="unsafe", BtnJumpURL="file:///x"),
                task(key="ad", kind="watch_ads_new"), task(key="purchase", Title="购买年卡"),
                task(key="game", kind="mini_game_singer"), task(key="only", BtnJumpURL="qqmusic://abc")]
        after = [old, completed(unlocked), opened, *rows[3:]]
        self.client.task_list.side_effect = [rows, after, [self.listen], rows]
        self.client.report_task.side_effect = [(True, 0), core.QQError("private-error")]
        one = self.check_at(2)
        self.assertEqual((one["visits"], one["confirmed"], one["action_errors"]), (2, 1, 1))
        self.check_at(30)
        three = self.check_at(180)
        self.assertEqual(three["visits"], 2)
        self.assertEqual(self.client.visit_task.call_args_list, [call(unlocked), call(opened)])
        self.assertEqual(self.client.report_task.call_args_list,
                         [call("selected-singer", unlocked), call("selected-singer", opened)])
        self.assertNotIn("private", str(self.record()))
        self.assertNotIn("private", str(routes.schedule_status()))

    def test_missing_task_is_not_later_treated_as_a_new_visit(self):
        original = task(key="old")
        self.client.task_list.side_effect = [[original, self.listen], [self.listen], [original, self.listen]]
        self.run_primary()
        self.check_at(2)
        self.client.visit_task.assert_not_called()
        self.client.report_task.assert_not_called()

    def test_failed_readback_preserves_progress_and_does_not_replay_new_visit(self):
        done = completed(task(key="signed"))
        self.run_primary([self.listen, done])
        rows = [self.listen, done, task()]
        self.client.task_list.side_effect = [rows, core.QQError("private"), [], rows]
        self.client.report_task.return_value = (True, 0)
        first = self.check_at(2)
        self.assertEqual((first["read_errors"], first["done"], first["confirmed"]), (1, 1, 0))
        self.assertIn("未能核对", routes.schedule_status()["message"])
        self.assertEqual(self.check_at(30)["read_errors"], 1)
        self.assertEqual(self.check_at(180)["read_errors"], 0)
        self.client.visit_task.assert_called_once()
        self.client.report_task.assert_called_once()

    def test_waiting_farm_only_uses_later_stock_and_requires_medal_verification(self):
        before = flower(AchievedTimes=2)
        self.run_primary([before])
        self.assertTrue(self.job.summary["medal"]["medals"][0]["tasks"][0]["waiting_for_flowers"])
        farm = FakeFarm()
        farm.shop["seeds"] = [free_flower_item()]
        seeds, farm.seeds = farm.seeds, []
        self.client.task_list.side_effect = [[before], [before], [before], [completed(before)]]
        real_run = farm_actions.run_free_farm

        def grow(*args, **kwargs):
            def sleep(delay):
                farm.now += delay
            return real_run(*args, **kwargs, clock=lambda: farm.now, sleep=sleep)

        with (patch.object(farm_actions, "FarmClient", return_value=farm),
              patch.object(farm_actions, "run_free_farm", side_effect=grow)):
            self.check_at(2)
            self.assertFalse(farm.writes())
            farm.seeds = seeds
            second = self.check_at(30)
            self.assertEqual((second["harvested"], second["done"], second["confirmed"]), (1, 0, 0))
            third = self.check_at(180)
            self.assertEqual((third["done"], third["total"], third["confirmed"]), (1, 1, 1))
        self.assertEqual([name for name, _ in farm.writes()], ["Plant", "Harvest"])
        self.assertNotIn("ShopList", [name for name, _ in farm.calls])
        self.client.grow_free_fan_flowers.assert_not_called()

    def test_second_seed_batch_requires_preceding_harvest_to_be_credited(self):
        self.run_primary([flower(AchievedTimes=1)])
        self.client.task_list.side_effect = [[flower(AchievedTimes=1)], [flower(AchievedTimes=1)],
                                             [flower(AchievedTimes=2)], [completed(flower())]]
        action = {"changed": True, "harvested": 1, "stop_reason": "暂无更多普通种子"}
        with patch.object(medal_followup, "resume_free_flowers", return_value=action) as grow:
            self.assertEqual(self.check_at(2)["confirmed"], 0)
            review = self.check_at(30)
            self.assertEqual((review["confirmed"], review["harvested"]), (1, 2))
            self.assertEqual(review["status"], "finished")
            self.assertEqual(grow.call_count, 2)

    def test_outstanding_harvest_must_not_consume_second_seed(self):
        self.run_primary([flower(AchievedTimes=1)])
        action = {"changed": True, "harvested": 1, "stop_reason": "暂无更多普通种子"}
        with patch.object(medal_followup, "resume_free_flowers", return_value=action) as grow:
            for minute in (2, 30, 180):
                self.assertEqual(self.check_at(minute)["confirmed"], 0)
            grow.assert_called_once()

    def test_unverified_harvest_in_primary_prevents_any_more_writes(self):
        self.client.grow_free_fan_flowers.return_value.update(harvested=1)
        self.run_primary([flower()])
        self.client.task_list.return_value = [flower(AchievedTimes=1)]
        with patch.object(medal_followup, "resume_free_flowers") as grow:
            self.check_at(2)
            self.check_at(30)
            grow.assert_not_called()

    def test_farm_changed_singer_cancels_continuation(self):
        self.run_primary([flower(AchievedTimes=1)])
        self.client.task_list.side_effect = [[{**flower(AchievedTimes=1), "BtnJumpURL": URL + "0"}],
                                             [flower(AchievedTimes=1)]]
        with patch.object(medal_followup, "resume_free_flowers") as grow:
            self.check_at(2)
            self.check_at(30)
            grow.assert_not_called()

    def test_ambiguous_farm_error_does_not_retry(self):
        self.run_primary([flower()])
        with patch.object(medal_followup, "resume_free_flowers",
                          side_effect=farm_actions.FarmError("private", changed=True)) as grow:
            self.assertEqual(self.check_at(2)["action_errors"], 1)
            self.check_at(30)
            self.check_at(180)
            grow.assert_called_once()
        self.assertNotIn("private", str(self.record()))

    def test_race_new_account_during_visit_blocks_report(self):
        self.run_primary()
        self.client.task_list.return_value = [self.listen, task()]
        self.client.visit_task.side_effect = lambda _: self.config.update(cookie="switched")
        review = self.check_at(2)
        self.assertEqual(review["status"], "stopped")
        self.client.report_task.assert_not_called()
        self.assertNotIn("result", routes.schedule_status()["last_trigger"])
        self.config["cookie"] = "private-cookie"
        self.check_at(30)
        self.client.visit_task.assert_called_once()

    def test_schedule_modes_and_prior_day_do_not_replay_or_expand_selection(self):
        self.run_primary()
        first = self.record()
        for update in ({"schedule_enabled": False}, {"medal_enable": False}, {"medal_tasks_enable": False},
                       {"auto_all_free": False}, {"cookie": ""}, {"cookie": "other-account"},
                       {"medal_selected_ids": None}, {"medal_selected_ids": []}, {"schedule_followup": False}):
            with self.subTest(update=update):
                changed = {**self.config, **update}
                if not medal_followup.enabled(changed) or changed["medal_selected_ids"] == []:
                    self.assertIsNone(medal_followup.build_plan(changed, self.job.run_id, self.job.summary))
                self.assertFalse(self.subject._same_run(changed, first["_plan"]))
        self.now = self.start_time + timedelta(hours=15)
        self.assertFalse(self.subject.tick())
        self.assertEqual(self.subject.snapshot()["last_trigger"]["review"]["status"], "expired")
        self.constructor.assert_not_called()

    def test_restart_and_two_schedulers_cannot_both_claim_same_followup(self):
        self.run_primary()
        self.now += timedelta(minutes=2)
        other = self.make_scheduler(core.Task())
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda item: item.tick(), [self.subject, other])), [False, False])
        self.client.task_list.assert_called_once_with("selected-singer")
        self.assertEqual(self.record()["review"]["checks"], 1)

    def test_busy_operation_defers_and_late_start_does_not_catch_up_in_a_burst(self):
        self.run_primary()
        with core.OPERATION_LOCK:
            self.assertEqual(self.check_at(2)["checks"], 0)
        review = self.check_at(45)
        self.assertEqual(review["next_at"][11:16], "12:30")
        self.check_at(46)
        self.assertEqual(self.check_at(190)["status"], "finished")
        self.assertEqual(self.client.task_list.call_count, 2)

    def test_new_manual_run_supersedes_pending_review_after_restart(self):
        self.run_primary()
        core.save_state({"last_run_id": "manual"})
        self.assertEqual(self.check_at(2, self.make_scheduler(core.Task()))["status"], "stopped")
        self.constructor.assert_not_called()

    def test_no_review_if_all_done_except_paid(self):
        self.run_primary([completed(self.listen), task("buy_foo", "paid")])
        self.assertNotIn("review", self.record())
        self.assertNotIn("_plan", self.record())

    def test_late_daily_run_cannot_queue_tomorrows_work(self):
        self.now = self.start_time.replace(hour=23, minute=59)
        self.run_primary()
        self.assertNotIn("review", self.record())

    def test_late_during_visit_blocks_report_and_next_day_starts_independently(self):
        self.run_primary()
        self.client.task_list.return_value = [self.listen, task()]

        def roll_over(_task):
            self.now = self.start_time + timedelta(days=1)

        self.client.visit_task.side_effect = roll_over
        self.assertEqual(self.check_at(2)["status"], "stopped")
        self.client.report_task.assert_not_called()
        with patch.object(self.job, "start_scheduled", return_value=True) as start:
            self.assertTrue(self.subject.tick())
            start.assert_called_once()

    def test_missing_primary_verification_only_permits_reads(self):
        self.client.task_list.side_effect = [[self.listen], core.QQError("private"), core.QQError("private")]
        with patch.object(core.time, "sleep"):
            self.run_primary()
        self.client.task_list.side_effect = [[completed(self.listen), task(), flower()]]
        review = self.check_at(2)
        self.assertEqual(review["done"], 1)
        self.assertEqual(self.client.mock_calls, [call.medals(), call.task_list("selected-singer")])

    def test_initial_list_outage_recovers_with_a_read_only_check(self):
        self.client.task_list.side_effect = core.QQError("private")
        with patch.object(core.time, "sleep"):
            self.run_primary()
        self.client.task_list.side_effect = [[task(), completed(self.listen)], [task(), completed(self.listen)]]
        self.assertEqual(self.check_at(2)["done"], 1)
        self.assertEqual(self.check_at(30)["done"], 1)
        self.assertEqual(self.client.mock_calls, [call.medals(), call.task_list("selected-singer")] * 2)
        self.assertNotIn("private", str(self.record()))

    def test_crash_after_claim_cannot_replay_and_has_no_private_error_text(self):
        self.run_primary()
        with patch.object(medal_followup, "check", side_effect=RuntimeError("private-link")):
            with self.assertRaises(RuntimeError):
                self.check_at(2)
        self.assertEqual(self.check_at(30)["status"], "interrupted")
        self.assertNotIn("private", str(self.record()))
        self.constructor.assert_not_called()

    def test_failure_storing_review_claim_retries_before_any_action(self):
        self.run_primary()
        with patch.object(self.subject, "_write_record", side_effect=OSError("private")):
            with self.assertRaises(OSError):
                self.check_at(2)
        self.constructor.assert_not_called()
        self.assertEqual(self.check_at(3)["checks"], 1)
        self.client.task_list.assert_called_once()

    def test_existing_exclusive_claim_blocks_replay_and_stale_next_time(self):
        self.run_primary()
        (self.root / "runs" / "2026-12-29.review-1").touch()
        self.check_at(30)
        info = routes.schedule_status()
        self.assertIn("复核中断", info["message"])
        self.assertNotIn("next_at", info["last_trigger"]["review"])
        self.constructor.assert_not_called()

    def test_corrupted_schedule_record_is_never_a_reason_to_run_again(self):
        self.run_primary()
        path = self.root / "runs" / "2026-12-29.json"
        record = self.record()
        for key in ("_source", "_plan", "finished_at", "result"):
            with self.subTest(key=key):
                broken = deepcopy(record)
                del broken[key]
                path.write_text(json.dumps(broken), "utf-8")
                self.assertFalse(self.subject.tick())
                self.assertEqual(routes.schedule_status()["last_trigger"]["status"], "unreadable")
        self.constructor.assert_not_called()

    def test_switch_off_cancels_remaining_work_before_due_and_cannot_resume_old_plan(self):
        self.run_primary()
        self.config["schedule_followup"] = False
        self.assertEqual(self.check_at(1)["status"], "stopped")
        self.config["schedule_followup"] = True
        self.check_at(30)
        self.constructor.assert_not_called()

    def test_disk_failure_after_visit_leaves_no_replayable_plan(self):
        self.run_primary()
        self.client.task_list.return_value = [self.listen, task()]
        real = self.subject._write_record

        def write(path, record):
            if record["review"]["status"] != "checking":
                raise OSError("private")
            real(path, record)

        with patch.object(self.subject, "_write_record", side_effect=write):
            with self.assertRaises(OSError):
                self.check_at(2)
        self.assertEqual(routes.schedule_status()["last_trigger"]["review"]["status"], "interrupted")
        self.assertNotIn("_plan", self.record())
        self.check_at(30, self.make_scheduler(core.Task()))
        self.client.visit_task.assert_called_once()
        self.client.report_task.assert_called_once()

    def test_real_worker_thread_writes_finish_even_if_it_finishes_immediately(self):
        finished = threading.Event()
        real = self.subject._finished

        def observe(*args):
            real(*args)
            finished.set()

        with patch.object(self.subject, "_finished", side_effect=observe):
            self.assertTrue(self.subject.tick())
            self.assertTrue(finished.wait(3))
        with core.OPERATION_LOCK:
            self.assertFalse(self.job.running)
            self.assertEqual(self.record()["status"], "finished")
            self.assertEqual(self.record()["review"]["status"], "waiting")


if __name__ == "__main__":
    unittest.main()
