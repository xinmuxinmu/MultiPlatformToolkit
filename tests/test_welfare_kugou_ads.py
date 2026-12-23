"""酷狗福利广告任务恢复的离线回归；所有请求均使用模拟响应。"""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import kugou_elder as elder, kugou_youth as youth


class KugouAdRestorationTests(unittest.TestCase):
    def test_ad_options_default_to_enabled(self):
        for module in (elder, youth):
            self.assertTrue(module.DEFAULTS["ad_enable"])
            self.assertTrue(module.DEFAULTS["double_enable"])
            self.assertEqual(module.ADS_REMOVED, [])
        self.assertTrue(elder.DEFAULTS["tryplay_enable"])

    def test_elder_restores_task_sources_and_caps(self):
        self.assertTrue({9, 45, 1107} <= {task[0] for task in elder.TASK_LIST})
        self.assertEqual(elder.task_source(1107), "46")
        self.assertEqual(elder.task_source(1164), "5")
        self.assertEqual(elder.task_source(1129), "5")
        self.assertEqual(elder.EXPECTED_CAP[9], 48)

    def test_elder_double_chain_sums_rewards_and_preserves_main_response(self):
        main = {"status": 1, "data": {"awards": {"coins": 100}, "double_code": "first"}}
        responses = [main,
                     {"status": 1, "data": {"awards": {"coins": 300}, "double_code": "second"}},
                     {"status": 1, "data": {"awards": {"coins": 500}}}]
        with patch.object(elder, "api", side_effect=responses) as request, \
                patch.object(elder, "double_sleep"), \
                patch.dict(elder.CFG, {"double_always": True}):
            coins, response, error = elder.submit_task(9, 100)
        self.assertEqual(coins, 900)
        self.assertIs(response, main)
        self.assertEqual(error, "")
        self.assertEqual(request.call_count, 3)
        first_double = request.call_args_list[1].kwargs["data"]
        self.assertEqual(first_double["double_code"], "first")
        self.assertEqual(first_double["use_uni_award"], 1)

    def test_elder_repeated_code_stops_and_lottery_body_has_pool(self):
        response = {"status": 1, "data": {"awards": {"coins": 100}, "double_code": "same"}}
        with patch.object(elder, "api", side_effect=lambda *a, **k: copy.deepcopy(response)) as request, \
                patch.object(elder, "double_sleep"), \
                patch.dict(elder.CFG, {"double_always": True}):
            coins, _, _ = elder.submit_task(1107, 100, "46")
        self.assertEqual(coins, 200)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[0].kwargs["data"]["lottery_pool"], elder.LOTTERY_POOL)

    def test_elder_can_disable_double_rewards(self):
        response = {"status": 1, "data": {"awards": {"coins": 100}, "double_code": "first"}}
        with patch.object(elder, "api", return_value=response) as request, \
                patch.dict(elder.CFG, {"double_always": False}):
            coins, _, _ = elder.submit_task(9, 100)
        self.assertEqual(coins, 100)
        self.assertEqual(request.call_count, 1)

    def test_elder_dispatch_restores_ads_and_special_tasks(self):
        submitted = []
        def info(tid, source=None):
            if tid == 1108:
                return {}, {"meals": [{"id": 1, "state": 0}], "max_done_count": 4}
            return {}, {"done_count": 0, "max_done_count": 1}
        with patch.object(elder, "do_signon", return_value=(True, "ok")), \
                patch.object(elder, "get_task_info", side_effect=info), \
                patch.object(elder, "submit_task", side_effect=lambda tid, *a: (submitted.append(tid) or (10, {"status": 1}, ""))), \
                patch.object(elder, "run_lottery", return_value=20) as lottery, \
                patch.object(elder, "run_tryplay", return_value=30) as tryplay, \
                patch.object(elder, "run_listen", return_value=40) as listen, \
                patch.object(elder, "sleep_rand"), \
                patch.dict(elder.CFG, {"ad_enable": True, "tryplay_enable": True, "shuffle_tasks": False}):
            total = elder.collect_tasks()
        self.assertIn(9, submitted)
        self.assertIn(45, submitted)
        self.assertNotIn(1107, submitted)
        self.assertEqual(total, len(submitted) * 10 + 90)
        lottery.assert_called_once_with()
        tryplay.assert_called_once_with()
        listen.assert_called_once_with()

    def test_elder_lottery_exchanges_then_submits(self):
        exchange = {"status": 1, "data": {"coins": 50, "lottery": {"chances": 1}}}
        draw = {"status": 1, "data": {"state": {"done_count": 1, "lottery": {"chances": 0}}}}
        with patch.object(elder, "get_task_info", return_value=({}, {"max_done_count": 1, "lottery": {"chances": 0}})), \
                patch.object(elder, "api", return_value=exchange) as request, \
                patch.object(elder, "submit_task", return_value=(100, draw, "")) as submit, \
                patch.object(elder, "double_sleep"), patch.object(elder, "sleep_rand"):
            coins = elder.run_lottery()
        self.assertEqual(coins, 150)
        self.assertEqual(request.call_args.args[0], "/lottery/exchange")
        submit.assert_called_once_with(1107, 100, "46", 0)

    def test_elder_lottery_with_missing_state_does_not_exchange(self):
        with patch.object(elder, "get_task_info", return_value=({}, {})), \
                patch.object(elder, "api") as request:
            self.assertEqual(elder.run_lottery(), 0)
        request.assert_not_called()

    def test_elder_failed_download_does_not_attempt_trial_step(self):
        info = {"status": 1, "data": {"state": {"max_done_count": 2, "extra_state": {
            "apps": {"example.pkg": {"status": 0, "app": "example"}}}}}}
        with patch.object(elder, "api", side_effect=[info, {"status": 0, "error": "条件未完成"}]) as request, \
                patch.object(elder, "sleep_rand"):
            coins = elder.run_tryplay()
        self.assertEqual(coins, 0)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args.kwargs["data"]["extra"]["award_type"], 1)

    def test_youth_restores_ad_tasks_but_keeps_original_sdk_limitation(self):
        self.assertEqual(youth.CFG["skip_taskids"], [2124])
        self.assertIn("/v1/ad/get_ad_vip_time", [row[0] for row in youth.WELFARE_READ])
        self.assertTrue(any("2124" in note and "未实现" in note for note in youth.NOTES))

    def test_youth_dispatches_open_ad_tasks_with_original_rewards(self):
        tasks = [{"profile": {"taskid": tid, "open": 1, "max_done_count": 1}, "state": {}}
                 for tid in (9, 45, 2022, 2124)]
        with patch.object(youth, "get_infos", return_value={"status": 1, "data": {"tasks": tasks}}), \
                patch.object(youth, "do_signon", return_value=(True, "ok")), \
                patch.object(youth, "submit_task_full", return_value=(50, {"status": 1}, "")) as submit, \
                patch.object(youth, "sleep_rand"), patch.dict(youth.CFG, {"skip_taskids": [2124]}):
            self.assertEqual(youth.collect_tasks(), 150)
        self.assertEqual([call.args for call in submit.call_args_list], [(9, 200), (45, 200), (2022, 100)])

    def test_youth_double_chain_continues_for_same_code_with_bounded_rounds(self):
        response = {"status": 1, "data": {"awards": {"coins": 100}, "double_code": "same"}}
        with patch.object(youth, "api", side_effect=lambda *a, **k: copy.deepcopy(response)) as request, \
                patch.object(youth.time, "sleep"), \
                patch.dict(youth.CFG, {"double_always": True, "double_max": 3}):
            coins, _, error = youth.submit_task_full(2022, 100)
        self.assertEqual(coins, 400)
        self.assertEqual(request.call_count, 4)
        self.assertEqual(error, "")

    def test_youth_failed_double_preserves_base_reward(self):
        responses = [{"status": 1, "data": {"awards": {"coins": 100}, "double_code": "first"}},
                     {"status": 0, "error": "未满足条件"}]
        with patch.object(youth, "api", side_effect=responses), \
                patch.object(youth.time, "sleep"), patch.dict(youth.CFG, {"double_always": True}):
            coins, response, error = youth.submit_task_full(9, 200)
        self.assertEqual(coins, 100)
        self.assertEqual(response["status"], 1)
        self.assertEqual(error, "")

    def test_youth_can_disable_double_rewards(self):
        response = {"status": 1, "data": {"awards": {"coins": 100}, "double_code": "first"}}
        with patch.object(youth, "api", return_value=response) as request, \
                patch.dict(youth.CFG, {"double_always": False}):
            coins, _, _ = youth.submit_task_full(9, 200)
        self.assertEqual(coins, 100)
        self.assertEqual(request.call_count, 1)

    def test_run_applies_switches_and_reenables_defaults_for_older_configs(self):
        for module in (elder, youth):
            account = {"remark": "test", "userid": "1"}
            parser = "parse_accounts_config" if module is youth else "parse_accounts"
            with patch.object(module, parser, return_value=[account]), \
                    patch.object(module, "_run_account", return_value={"ok": True}), \
                    patch.dict(module.CFG):
                module.run({"ad_enable": False, "double_enable": False, "tryplay_enable": False}, lambda _msg: None)
                self.assertFalse(module.CFG["double_always"])
                if module is youth:
                    self.assertEqual(module.CFG["skip_taskids"], [9, 45, 2022, 2124])
                else:
                    self.assertFalse(module.CFG["ad_enable"])
                    self.assertFalse(module.CFG["tryplay_enable"])
                module.run({}, lambda _msg: None)
                self.assertTrue(module.CFG["double_always"])
                if module is youth:
                    self.assertEqual(module.CFG["skip_taskids"], [2124])
                else:
                    self.assertTrue(module.CFG["ad_enable"])
                    self.assertTrue(module.CFG["tryplay_enable"])


if __name__ == "__main__":
    unittest.main()
