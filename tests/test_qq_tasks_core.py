"""QQ 音乐任务路由及真实回读约束；所有网络和账号存储均为离线替身。"""
from copy import deepcopy
from email.message import Message
import io
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.request
from urllib.response import addinfourl
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import core


GAME_URL = "https://game.y.qq.com/tmegames/web_pages/qm_tonglou/index.html?singerId=1"
COMPANION_URL = ("https://i2.y.qq.com/n3/client/pages/ai_player_companion/index.html"
                 "?roleId=123&bizId=456")
CARD_URL = "https://i2.y.qq.com/n3/client/pages/draw_cards/index.html?pool_id=123-1"
FLIP_URL = ("https://y.qq.com/m/client/starlight_game/index.html"
            "?_hidehd=1&biz=singermedal&issue=974436")
FARM_URL = "https://game.y.qq.com/tmegames/plantgrow_qm/index.html?starId=974419"
MERGE_URL = "https://game.y.qq.com/tmegames/qm_merge_arena/index.html?id=974419"
TOWER_URL = GAME_URL + "&source=medal&type=xzgl"


def task(kind="page_browsed", **extra):
    return {"TaskID": kind, "TaskType": kind, "Title": "免费任务", "Status": 0,
            "AchievedTimes": 0, "TotalTimes": 1, "NeedReportCondition": 1,
            "BtnJumpURL": "https://y.qq.com/", "ExtInfoStr": "offline-proof", **extra}


def client_for(before, after=None):
    client = Mock()
    client.task_list.side_effect = [deepcopy(before), deepcopy(before if after is None else after)]
    client.report_task.return_value = (True, 0)
    client.report_share.return_value = (True, 0)
    return client


class TaskRoutingTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch.object(core.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def test_supported_actions_use_their_real_action_not_condition_report(self):
        cases = [("set_medal_role_ai_player_singer", COMPANION_URL, "set_free_companion"),
                 ("mini_game", FLIP_URL, "play_http_game"),
                 ("mini_game", TOWER_URL, "play_http_game"),
                 ("mini_game_singer", MERGE_URL, "play_http_game"),
                 ("farm_game_plant_fan_flower", FARM_URL, "grow_free_fan_flowers"),
                 ("medal_card_draw_card", CARD_URL, "draw_card")]
        for kind, url, method in cases:
            with self.subTest(kind=kind):
                before = task(kind, BtnJumpURL=url)
                client = client_for([before], [{**before, "Status": 2, "AchievedTimes": 1}])
                out = core.complete_medal_tasks(client, "1", allow_card_draw=True)
                getattr(client, method).assert_called_once()
                client.report_task.assert_not_called()
                self.assertEqual(out["auto"], 1)
                self.assertTrue(out["tasks"][0]["verified"])

    def test_flip_task_uses_server_entry_nested_in_ext_info(self):
        before = task(
            "mini_game_singer", BtnJumpURL="none",
            ExtInfoStr=(
                '{"BtnJumpURL":"https://y.qq.com/m/client/starlight_game/'
                'index.html?_hidehd=1&biz=singermedal&issue=974436"}'))
        self.assertEqual(core._task_url(before), FLIP_URL)
        self.assertEqual(core._task_capability(before)[0], "auto")
        client = client_for([before], [{**before, "Status": 2, "AchievedTimes": 1}])
        result = core.complete_medal_tasks(client, "974436")
        client.play_http_game.assert_called_once_with(before)
        client.report_task.assert_not_called()
        self.assertEqual(result["auto"], 1)

    def test_successful_action_without_server_progress_stays_pending(self):
        before = task("mini_game", BtnJumpURL=FLIP_URL)
        client = client_for([before])
        out = core.complete_medal_tasks(client, "1")
        self.assertEqual(out["auto"], 0)
        self.assertFalse(out["tasks"][0]["done"])
        self.assertEqual(out["pending"], ["免费任务"])
        self.assertEqual(out["unfinished"], 1)
        self.assertEqual(out["skipped"], 0)

    def test_partial_flip_game_count_is_visible_without_completing_task(self):
        before = task("mini_game_singer", BtnJumpURL=FLIP_URL,
                      ExtInfoStr='{"PlayedCount":3,"TotalPlayCount":6}')
        client = client_for([before])
        result = core.complete_medal_tasks(client, "974436")
        view = result["tasks"][0]
        self.assertEqual((view["finish"], view["need"]), (3, 6))
        self.assertFalse(view["done"])
        self.assertEqual((result["done"], result["auto"]), (0, 0))

    def test_no_free_game_result_logs_limit_without_inventing_reward(self):
        before = task("mini_game", BtnJumpURL=FLIP_URL)
        client = client_for([before])
        client.play_http_game.return_value = {"played": 0, "msg": "今日免费翻卡次数已用完"}
        result = core.complete_medal_tasks(client, "974436")
        self.assertEqual(result["action_messages"], ["免费任务：今日免费翻卡次数已用完"])
        self.assertEqual(result["auto"], 0)

    def test_partial_farm_harvest_is_visible_without_completing_task(self):
        before = task("farm_game_plant_fan_flower", BtnJumpURL=FARM_URL, TotalTimes=3)
        after = {**before, "AchievedTimes": 2}
        client = client_for([before], [after])
        result = core.complete_medal_tasks(client, "974436")
        client.grow_free_fan_flowers.assert_called_once_with(before)
        client.report_task.assert_not_called()
        self.assertEqual(result["tasks"][0]["finish"], 2)
        self.assertEqual((result["done"], result["auto"]), (0, 0))
        self.assertEqual(result["pending"], [before["Title"]])

    def test_declared_blind_box_browse_visits_reports_and_requires_readback(self):
        before = task(
            "page_browsed", Title="小红书分享你抽到的盲盒！",
            BtnJumpURL=("https://i2.y.qq.com/n3/medal_collection/pages/"
                        "medal_collection_v3/skin_blind_box.html?blindbox_id=36"))
        for credited in (False, True):
            with self.subTest(credited=credited):
                after = {**before, "Status": 2, "AchievedTimes": 1} if credited else before
                client = client_for([before], [after])
                result = core.complete_medal_tasks(client, "1")
                client.visit_task.assert_called_once_with(before)
                client.report_task.assert_called_once_with("1", before)
                self.assertEqual(result["auto"], int(credited))
                self.assertEqual(result["tasks"][0]["done"], credited)
                self.assertEqual(result["pending"], [] if credited else [before["Title"]])

    def test_blind_box_without_browse_or_ad_action_stays_manual(self):
        url = ("https://i2.y.qq.com/n3/medal_collection/pages/"
               "medal_collection_v3/skin_blind_box.html?blindbox_id=36")
        browse = task("page_browsed", BtnJumpURL=url, NeedReportCondition=0)
        self.assertEqual(core._task_capability(browse)[0], "manual")
        client = client_for([browse])
        result = core.complete_medal_tasks(client, "1")
        client.visit_task.assert_not_called()
        client.report_task.assert_not_called()
        self.assertEqual(len(result["manual"]), 1)
        for kind, method in (("share_skin_blind_box_homepage", "report_share"),
                             ("watch_ads_blind_box_singer", "report_task")):
            with self.subTest(kind=kind):
                before = task(kind, BtnJumpURL=url, NeedReportCondition=1)
                client = client_for([before])
                result = core.complete_medal_tasks(client, "1")
                client.visit_task.assert_not_called()
                self.assertEqual(result["auto"], 0)
                if kind == "watch_ads_blind_box_singer":
                    getattr(client, method).assert_not_called()
                    self.assertEqual(len(result["manual"]), 1)
                else:
                    getattr(client, method).assert_called_once_with("1", before)
                    self.assertEqual(result["pending"], [before["Title"]])

    def test_share_tasks_attempt_condition_report_without_visit(self):
        for kind in ("share_song", "share_medal"):
            with self.subTest(kind=kind):
                before = task(kind, BtnJumpURL="", TotalTimes=3, NeedReportCondition=0)
                self.assertEqual(core._task_capability(before)[0], "auto")
                after = {**before, "Status": 2, "AchievedTimes": 3}
                client = client_for([before], [after])
                client.task_list.side_effect = [[deepcopy(before)], [deepcopy(after)],
                                                [deepcopy(after)]]
                out = core.complete_medal_tasks(client, "1")
                client.report_share.assert_called_once_with("1", before)
                client.visit_task.assert_not_called()
                client.report_task.assert_not_called()
                self.assertEqual(out["auto"], 1)
                self.assertTrue(out["tasks"][0]["done"])

    def test_share_progress_requires_server_readback_and_stops_after_one_attempt(self):
        before = task("share_song", BtnJumpURL="", TotalTimes=3, NeedReportCondition=0)
        client = client_for([before])
        client.task_list.side_effect = [[deepcopy(before)], [deepcopy(before)],
                                        [deepcopy(before)]]
        out = core.complete_medal_tasks(client, "1")
        client.report_share.assert_called_once_with("1", before)
        client.visit_task.assert_not_called()
        self.assertEqual(out["auto"], 0)
        self.assertEqual(out["failed"], [])
        self.assertEqual(out["pending"], [before["Title"]])

    def test_share_report_rejection_is_recorded_as_failure(self):
        before = task("share_medal", BtnJumpURL="", TotalTimes=3, NeedReportCondition=0)
        client = client_for([before])
        client.report_share.return_value = (False, 20555)
        out = core.complete_medal_tasks(client, "1")
        client.report_share.assert_called_once_with("1", before)
        client.visit_task.assert_not_called()
        self.assertEqual(out["auto"], 0)
        self.assertEqual(len(out["failed"]), 1)
        self.assertIn("20555", out["failed"][0])
        self.assertIn("核对任务前置条件", out["failed"][0])
        self.assertNotIn("观看对应视频", out["failed"][0])

    def test_known_client_requirements_never_report_in_place_of_a_real_action(self):
        cases = [
            ("watch_ads_new", 20555, "观看视频"),
            ("watch_ads_blind_box_singer", 20555, "观看视频"),
            ("second_click_ads_singer", 20555, "观看视频"),
            ("listen_song", 10014, "完整收听"),
            ("mp_reward_light", 10014, "歌曲推广"),
            ("ai_sing_singer", 10014, "演唱应援"),
        ]
        for kind, code, hint in cases:
            with self.subTest(kind=kind):
                before = task(kind, TotalTimes=3)
                client = client_for([before])
                client.report_task.return_value = (False, code)
                out = core.complete_medal_tasks(client, "1")
                client.report_task.assert_not_called()
                self.assertEqual((out["auto"], out["fail"], out["skipped"]), (0, 0, 1))
                self.assertEqual(out["pending"], [])
                self.assertFalse(out["tasks"][0]["done"])
                self.assertIn(hint, out["manual"][0])

    def test_unknown_report_code_keeps_the_original_error(self):
        before = task("page_browsed")
        client = client_for([before])
        client.report_task.return_value = (False, 12345)
        out = core.complete_medal_tasks(client, "1")
        self.assertEqual(out["failed"], ["免费任务（上报被拒绝（code=12345））"])

    def test_client_action_credited_during_run_is_not_claimed_as_automatic_completion(self):
        before = task("listen_song")
        after = {**before, "Status": 2, "AchievedTimes": 1}
        client = client_for([before], [after])
        client.report_task.return_value = (False, 10014)
        out = core.complete_medal_tasks(client, "1")
        self.assertEqual((out["auto"], out["fail"]), (0, 0))
        client.report_task.assert_not_called()
        self.assertEqual(out["failed"], [])
        self.assertTrue(out["tasks"][0]["done"])

    def test_locked_deluxe_box_task_requires_payment(self):
        task_row = task("watch_ads_spbox_singer", SuperBoxOnly=True, _SuperBoxEnabled=False)
        capability, reason = core._task_capability(task_row)
        self.assertEqual(capability, "paid")
        self.assertIn("豪华宝箱", reason)

    def test_extra_ad_task_attempts_report_once_when_progress_is_not_confirmed(self):
        extra = task("watch_ads_lottery", TaskID="lottery-task", TotalTimes=2)
        client = Mock()
        client.task_list.return_value = [task("sign_in")]
        client.report_share.return_value = (True, 0)
        client.extra_tasks.return_value = [deepcopy(extra)]
        out = core.complete_medal_tasks(client, "1")
        client.report_share.assert_called_once_with("1", extra)
        self.assertEqual(out["auto"], 0)
        self.assertEqual(out["done"], 0)
        self.assertEqual(len(out["failed"]), 1)
        self.assertIn("未计入", out["failed"][0])

    def test_extra_ad_task_rejection_is_recorded_as_failure(self):
        extra = task("watch_ads_lottery", TaskID="lottery-task", TotalTimes=3)
        client = Mock()
        client.task_list.return_value = [task("sign_in")]
        client.report_share.return_value = (False, 20555)
        client.extra_tasks.return_value = [deepcopy(extra)]
        out = core.complete_medal_tasks(client, "1")
        client.report_share.assert_called_once_with("1", extra)
        self.assertEqual(out["auto"], 0)
        self.assertEqual(len(out["failed"]), 1)
        self.assertIn("20555", out["failed"][0])
        self.assertIn("观看对应视频", out["failed"][0])

    def test_extra_tasks_respect_selected_types(self):
        extra = task("watch_ads_lottery", TaskID="lottery-task")
        client = Mock()
        client.task_list.return_value = [task("sign_in")]
        client.extra_tasks.return_value = [extra]
        out = core.complete_medal_tasks(client, "1", selected=["listen_song"])
        client.report_share.assert_not_called()
        client.report_extra_task.assert_not_called()
        self.assertEqual((out["auto"], out["fail"]), (0, 0))

    def test_extra_tasks_skip_paid_hidden_or_unavailable_conditions(self):
        cases = [
            ({"SuperBoxOnly": True, "_SuperBoxEnabled": False}, "paid"),
            ({"SuperBoxOnly": True}, "manual"),
            ({"Title": "开通超级会员领取奖励"}, "paid"),
            ({"Status": 3}, "unavailable"),
            ({"Status": 4}, "unavailable"),
            ({"BtnState": 1}, "unavailable"),
        ]
        for values, bucket in cases:
            with self.subTest(values=values):
                extra = task("watch_ads_lottery", TaskID="lottery-task", **values)
                client = Mock()
                client.task_list.return_value = [task("sign_in")]
                client.extra_tasks.return_value = [extra]
                out = core.complete_medal_tasks(client, "1")
                client.report_share.assert_not_called()
                client.report_extra_task.assert_not_called()
                self.assertEqual((out["auto"], out["fail"]), (0, 0))
                self.assertEqual(len(out[bucket]), 1)

    def test_extra_task_stops_when_next_step_becomes_unavailable(self):
        before = task("watch_ads_lottery", TaskID="lottery-task", TotalTimes=3)
        unavailable = {**before, "AchievedTimes": 1, "BtnState": 1}
        client = Mock()
        client.task_list.return_value = [task("sign_in")]
        client.report_share.return_value = (True, 0)
        client.extra_tasks.side_effect = [[before], [unavailable], [unavailable]]
        out = core.complete_medal_tasks(client, "1")
        client.report_share.assert_called_once_with("1", before)
        self.assertEqual((out["auto"], out["fail"]), (0, 0))
        self.assertIn("当前进度 1/3", out["action_messages"][0])

    def test_extra_ad_task_only_counts_after_server_readback(self):
        before = task("watch_ads_lottery", TaskID="lottery-task", TotalTimes=1)
        after = {**before, "Status": 2, "AchievedTimes": 1}
        client = Mock()
        client.task_list.return_value = [task("sign_in")]
        client.report_share.return_value = (True, 0)
        client.extra_tasks.side_effect = [[deepcopy(before)], [deepcopy(after)]]
        out = core.complete_medal_tasks(client, "1")
        client.report_share.assert_called_once_with("1", before)
        self.assertEqual(out["auto"], 1)
        self.assertEqual(out["failed"], [])

    def test_extra_client_ad_tasks_remain_pending_without_reporting(self):
        for kind in ("second_click_ads_singer", "npickone_task_extra_watch_ad",
                     "blind_task_extra_watch_ad", "watch_ads_blind_box_singer"):
            with self.subTest(kind=kind):
                extra = task(kind, TaskID="x", TotalTimes=1)
                client = Mock()
                client.task_list.return_value = [task("sign_in")]
                client.report_share.return_value = (True, 0)
                client.extra_tasks.return_value = [deepcopy(extra)]
                out = core.complete_medal_tasks(client, "1")
                client.report_share.assert_not_called()
                self.assertEqual(out["auto"], 0)
                self.assertEqual(len(out["manual"]), 1)

    def test_failed_readback_never_invents_completed_status(self):
        before = task("set_medal_role_ai_player_singer", BtnJumpURL=COMPANION_URL)
        client = client_for([before])
        client.task_list.side_effect = [[before], core.QQError("offline"), core.QQError("offline")]
        out = core.complete_medal_tasks(client, "1")
        self.assertEqual(out["auto"], 0)
        self.assertFalse(out["tasks"][0]["verified"])
        self.assertFalse(out["tasks"][0]["done"])
        self.assertTrue(out["verify_error"])

    def test_free_reportable_tasks_attempt_report_while_paid_and_unknown_stay_blocked(self):
        attempt = ["calendar_reminder"]
        paid = ["watch_ads_spbox_singer", "buy_product_singer"]
        other = ["farm_game_plant_fan_flower", "mini_game_singer", "future_action",
                 "watch_ads_new", "watch_ads_blind_box_singer", "mp_reward_light", "listen_song", "ai_sing_singer"]
        before = [task(kind, **({"SuperBoxOnly": True, "_SuperBoxEnabled": False}
                               if kind == "watch_ads_spbox_singer" else {}))
                  for kind in attempt + paid + other]
        client = client_for(before)
        result = core.complete_medal_tasks(client, "1")
        self.assertEqual(client.report_task.call_count, len(attempt))
        client.report_share.assert_not_called()
        client.visit_task.assert_not_called()
        client.play_http_game.assert_not_called()
        client.grow_free_fan_flowers.assert_not_called()
        client.draw_card.assert_not_called()
        client.set_free_companion.assert_not_called()
        self.assertEqual(result["auto"], 0)
        self.assertEqual(len(result["paid"]), len(paid))
        self.assertEqual(len(result["manual"]), len(other))
        self.assertEqual(result["pending"], ["免费任务"] * len(attempt))

    def test_watch_ads_attempts_condition_report_and_requires_readback(self):
        before = task("watch_ads", BtnJumpURL="", TotalTimes=2)
        self.assertEqual(core._task_capability(before)[0], "auto")
        mid = {**before, "AchievedTimes": 1}
        after = {**before, "Status": 2, "AchievedTimes": 2}
        client = Mock()
        client.task_list.side_effect = [[deepcopy(before)], [deepcopy(mid)], [deepcopy(after)]]
        client.report_task.return_value = (True, 0)
        out = core.complete_medal_tasks(client, "1")
        self.assertEqual(client.report_task.call_count, 2)
        client.visit_task.assert_not_called()
        self.assertEqual(out["auto"], 1)
        self.assertTrue(out["tasks"][0]["done"])
        self.assertIn("条件上报 2 次", out["action_messages"][0])

    def test_watch_ads_stops_after_one_attempt_when_progress_not_confirmed(self):
        before = task("watch_ads", BtnJumpURL="", TotalTimes=3)
        client = client_for([before])
        client.task_list.side_effect = [[deepcopy(before)], [deepcopy(before)],
                                        [deepcopy(before)]]
        out = core.complete_medal_tasks(client, "1")
        client.report_task.assert_called_once_with("1", before)
        client.visit_task.assert_not_called()
        self.assertEqual(out["auto"], 0)
        self.assertEqual(out["failed"], [])
        self.assertEqual(out["pending"], [before["Title"]])

    def test_linkless_page_browsed_attempts_condition_report_and_paid_titles_stay_blocked(self):
        free = task("page_browsed", BtnJumpURL="", NeedReportCondition=0)
        self.assertEqual(core._task_capability(free)[0], "auto")
        client = client_for([free])
        out = core.complete_medal_tasks(client, "1")
        client.visit_task.assert_not_called()
        client.report_task.assert_called_once_with("1", free)
        self.assertEqual(out["pending"], [free["Title"]])
        app_link = task(
            "page_browsed", NeedReportCondition=1,
            BtnJumpURL="qqmusic://qq.com/ui/openUrl?p=https%3A%2F%2Fwww.xiaohongshu.com%2Fuser%2Fprofile%2F1")
        self.assertEqual(core._task_capability(app_link)[0], "auto")
        client = client_for([app_link])
        core.complete_medal_tasks(client, "1")
        client.visit_task.assert_not_called()
        client.report_task.assert_called_once_with("1", app_link)
        paid = task("page_browsed", BtnJumpURL="", Title="开通超级会员天卡！领取心动鱼你")
        self.assertEqual(core._task_capability(paid)[0], "paid")
        linked = task("page_browsed", BtnJumpURL="https://y.qq.com/", NeedReportCondition=0)
        self.assertEqual(core._task_capability(linked)[0], "manual")

    def test_unknown_action_cannot_be_promoted_by_report_flag(self):
        for kind in ("future_action", "do_something_new", ""):
            with self.subTest(kind=kind):
                client = client_for([task(kind)])
                result = core.complete_medal_tasks(client, "1")
                client.visit_task.assert_not_called()
                client.report_task.assert_not_called()
                self.assertEqual(result["auto"], 0)
                self.assertEqual(len(result["manual"]), 1)

    def test_payment_destination_cannot_be_promoted_as_free_browse(self):
        for url in ("https://pay.qq.com/", "https://y.qq.com/checkout/index.html",
                    "https://i2.y.qq.com/n3/cm/pages/popup/pay_ark_popup/index.html",
                    "https://y.qq.com/n3/cm/pages/album/buysong/index.html"):
            with self.subTest(url=url):
                client = client_for([task(BtnJumpURL=url)])
                result = core.complete_medal_tasks(client, "1")
                client.visit_task.assert_not_called()
                client.report_task.assert_not_called()
                self.assertEqual(len(result["paid"]), 1)

    def test_invalid_web_port_or_control_char_does_not_visit_or_report(self):
        for url in ("https://y.qq.com:invalid/", "https://y.qq.com:8443/",
                    "https://y.qq.com/" + chr(10) + "private"):
            with self.subTest(url=url):
                client = client_for([task(BtnJumpURL=url)])
                core.complete_medal_tasks(client, "1")
                client.visit_task.assert_not_called()
                client.report_task.assert_not_called()

    def test_draw_requires_explicit_resource_switch_and_is_bounded_to_one(self):
        before = task("medal_card_draw_card", BtnJumpURL=CARD_URL, TotalTimes=8)
        client = client_for([before])
        core.complete_medal_tasks(client, "1")
        client.draw_card.assert_not_called()
        client = client_for([before])
        core.complete_medal_tasks(client, "1", allow_card_draw=True)
        client.draw_card.assert_called_once_with("123-1", allow_existing_chances=True)

    def test_explicit_task_selection_is_respected(self):
        before = task("mini_game", BtnJumpURL=FLIP_URL)
        for selected in ([], ["page_browsed"]):
            client = client_for([before])
            out = core.complete_medal_tasks(client, "1", selected)
            client.play_http_game.assert_not_called()
            self.assertEqual(out["unselected"], 1)
            self.assertEqual(out["skipped"], 1)

    def test_already_completed_task_does_not_write(self):
        before = task("mini_game", BtnJumpURL=FLIP_URL, Status="2")
        client = client_for([before])
        out = core.complete_medal_tasks(client, "1")
        client.play_http_game.assert_not_called()
        self.assertEqual(out["auto"], 0)

    def test_readback_picks_up_new_and_newly_open_free_visits_only_once(self):
        first = task(TaskID="first")
        locked = task(TaskID="locked", BtnState=1)
        opened = {**locked, "BtnState": 0}
        new = task(TaskID="fresh")
        excluded = [task(TaskID="pay", Title="开通会员"), task(TaskID="empty", BtnJumpURL=""),
                    task(TaskID="other", NeedReportCondition=0), task(TaskID="", Title="无标识"),
                    task("mini_game_singer", BtnJumpURL=MERGE_URL), task("listen_song"),
                    task("medal_card_draw_card", BtnJumpURL=CARD_URL)]
        appeared = [first, opened, new, *excluded]
        final = [first, dict(opened, Status=2), dict(new, Status=2), *excluded,
                 task(TaskID="would_require_third_pass")]
        client = Mock()
        client.task_list.side_effect = [[first, locked], appeared, final]
        client.extra_tasks.return_value = []
        client.report_task.side_effect = [(False, 12345), (True, 0), (True, 0)]
        out = core.complete_medal_tasks(client, "one", allow_card_draw=True)
        self.assertEqual([c.args[0] for c in client.visit_task.call_args_list], [first, opened, new])
        client.play_http_game.assert_not_called()
        client.draw_card.assert_not_called()
        self.assertEqual((out["followup_count"], out["done"], out["auto"], out["fail"]), (2, 2, 2, 1))
        self.assertEqual(client.task_list.call_count, 3)
        self.assertEqual(out["unavailable"], [])
        self.assertEqual(out["card_pools"], [])
        self.assertIn("12345", out["failed"][0])

    def test_followup_respects_manual_selection_and_does_not_retry_indeterminate_writes(self):
        first = task(TaskID="first")
        second = task(TaskID="second")
        for selected in ([], ["listen_song"], ["page_browsed"]):
            client = Mock()
            client.task_list.side_effect = [[first], [first, second], core.QQError("offline"),
                                            core.QQError("offline")]
            client.extra_tasks.return_value = []
            client.report_task.return_value = (True, 0)
            with self.subTest(selected=selected):
                out = core.complete_medal_tasks(client, "one", selected)
                enabled = "page_browsed" in selected
                self.assertEqual(client.report_task.call_count, 2 if enabled else 0)
                self.assertEqual(out["auto"], 0)
                self.assertEqual(bool(out["verify_error"]), enabled)
                self.assertEqual([t["verified"] for t in out["tasks"]], [not enabled] * 2)

    def test_latest_list_skips_already_credited_or_removed_later_tasks(self):
        first = task(TaskID="first", TotalTimes=2)
        before = [first, task(TaskID="other"), task("mini_game_singer", BtnJumpURL=MERGE_URL)]
        mid = [dict(first, AchievedTimes=1), dict(before[1], Status=2)]
        client = Mock()
        client.extra_tasks.return_value = []
        client.task_list.side_effect = [before, mid, [dict(first, Status=2), mid[1]]]
        client.report_task.return_value = (True, 0)
        out = core.complete_medal_tasks(client, "one")
        self.assertEqual(client.visit_task.call_count, 2)
        client.play_http_game.assert_not_called()
        self.assertEqual((out["done"], out["auto"]), (2, 1))

    def test_same_id_replaced_with_another_completed_task_is_not_credit(self):
        first = task(TaskID="shared")
        client = client_for([first], [task("listen_song", TaskID="shared", Status=2)])
        out = core.complete_medal_tasks(client, "one")
        self.assertEqual(out["auto"], 0)
        self.assertIn("未确认完成", out["pending_log"][0])

    def test_duplicate_entry_skipped_but_different_identifiers_with_same_title_are_distinct(self):
        main = task("watch_ads_new", TaskID="main", Title="视频")
        extra = [task("second_click_ads_singer", TaskID=str(i), Title="二次激励") for i in range(3)]
        client = client_for([main])
        client.extra_tasks.return_value = [main, *extra, extra[-1]]
        client.report_task.return_value = client.report_share.return_value = (False, 20555)
        out = core.complete_medal_tasks(client, "one")
        self.assertEqual((client.report_task.call_count, client.report_share.call_count), (0, 0))
        self.assertEqual((out["fail"], out["extra_fail"], len(set(out["manual"]))), (0, 0, 4))
        self.assertEqual(out["remaining"], [])
        self.assertEqual(out["pending_log"], [])
        self.assertEqual(out["tasks"][0]["capability"], "manual")

    def test_extra_only_completion_is_separate_from_medal_progress(self):
        current = task("watch_ads_lottery", TaskID="extra")
        client = client_for([task("sign_in", Status=2)])
        client.extra_tasks.side_effect = [[current], [dict(current, Status=2)]]
        result = core.complete_medal_tasks(client, "one")
        self.assertEqual((result["auto"], result["extra_auto"], result["total"], result["done"]),
                         (1, 1, 1, 1))

    def test_real_action_failure_is_reported_once_and_other_tasks_continue(self):
        before = [task("mini_game", BtnJumpURL=FLIP_URL), task()]
        after = [before[0], {**before[1], "Status": 2}]
        client = client_for(before, after)
        client.play_http_game.side_effect = core.QQError("无免费体力")
        out = core.complete_medal_tasks(client, "1")
        client.play_http_game.assert_called_once()
        client.visit_task.assert_called_once()
        self.assertEqual(out["fail"], 1)
        self.assertEqual(out["auto"], 1)

    def test_http_error_does_not_leak_url_secret_or_report_condition(self):
        secret = "sentinel-private-task-token"
        before = task(BtnJumpURL=f"https://y.qq.com/page?token={secret}")
        client = core.MusicClient("uin=123; qqmusic_key=offline")
        client.task_list = Mock(side_effect=[[before], [before]])
        client.report_task = Mock()
        opener = Mock()
        opener.open.side_effect = RuntimeError(before['BtnJumpURL'])
        with patch("modules.qq_tasks.http_tasks.urllib.request.build_opener", return_value=opener):
            result = core.complete_medal_tasks(client, "1")
        client.report_task.assert_not_called()
        self.assertEqual(result["fail"], 1)
        self.assertNotIn(secret, repr(result["failed"]))
        self.assertEqual(result["failed"], [
            "免费任务（任务页面 HTTP 访问失败，未上报完成）"])

    def test_unverified_games_stay_manual_with_report_condition(self):
        before = task("mini_game", BtnJumpURL=GAME_URL)
        client = client_for([before])
        result = core.complete_medal_tasks(client, "1")
        client.play_http_game.assert_not_called()
        client.report_task.assert_not_called()
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(len(result["manual"]), 1)

    def test_merge_game_dispatch_uses_entry_object_not_medal_id(self):
        before = task("mini_game_singer", BtnJumpURL=MERGE_URL)
        client = core.MusicClient("uin=123; qqmusic_key=offline")
        with patch("modules.qq_tasks.merge_game.play_free_merge_game",
                   return_value={"played": 1}) as play:
            result = client.play_http_game(before)
        play.assert_called_once_with(client, "974419")
        self.assertEqual(result, {"played": 1})

    def test_tower_dispatch_uses_validated_singer_entry(self):
        before = task("mini_game", BtnJumpURL=TOWER_URL)
        client = core.MusicClient("uin=123; qqmusic_key=offline")
        with patch("modules.qq_tasks.tower_game.play_free_tower_game",
                   return_value={"played": 0, "msg": "今日免费盖楼次数已用完"}) as play:
            result = client.play_http_game(before)
        play.assert_called_once_with(client, "1")
        self.assertEqual(result["played"], 0)

    def test_merge_runtime_failure_never_falls_through_to_tower(self):
        from modules.qq_tasks.merge_game import MergeGameError
        client = core.MusicClient("uin=123; qqmusic_key=offline")
        with patch("modules.qq_tasks.merge_game.play_free_merge_game",
                   side_effect=MergeGameError("已停止", changed=True)) as merge, \
             patch("modules.qq_tasks.tower_game.play_free_tower_game") as tower:
            with self.assertRaisesRegex(core.QQError, "已停止"):
                client.play_http_game(task("mini_game_singer", BtnJumpURL=MERGE_URL))
        merge.assert_called_once()
        tower.assert_not_called()


class CoreHTTPTests(unittest.TestCase):
    def test_authenticated_rpc_redirects_stop_before_second_request(self):
        build_opener = urllib.request.build_opener
        start = "https://u.y.qq.com/cgi-bin/musicu.fcg"
        for code in (301, 302, 303, 307, 308):
            for destination in ("https://external.example/collect",
                                "http://u.y.qq.com/insecure", start + "?again=1"):
                with self.subTest(code=code, destination=destination):
                    requests = []

                    class Transport(urllib.request.BaseHandler):
                        handler_order = 100

                        def https_open(self, req):
                            requests.append(req.full_url)
                            headers = Message()
                            headers["Location"] = destination
                            response = addinfourl(io.BytesIO(b"redirect"), headers, req.full_url, code)
                            response.msg = "Redirect"
                            return response

                        http_open = https_open

                    transport = Transport()
                    with patch.object(core.urllib.request, "build_opener",
                                      side_effect=lambda *handlers: build_opener(*handlers, transport)):
                        with self.assertRaises(core.QQError) as raised:
                            core._post_json(start, "{}", {"Cookie": "offline-secret"})
                    self.assertEqual(requests, [start])
                    self.assertNotIn(destination, str(raised.exception))
                    self.assertNotIn("offline-secret", str(raised.exception))

    def test_rpc_network_errors_do_not_expose_account_details(self):
        opener = Mock()
        opener.open.side_effect = RuntimeError("private-cookie private-auth-url")
        with patch.object(core.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(core.QQError) as raised:
                core._post_json("https://u.y.qq.com/cgi-bin/musicu.fcg", "{}", {})
        self.assertNotIn("private", str(raised.exception))


class DrawCardTests(unittest.TestCase):
    def setUp(self):
        self.client = core.MusicClient("uin=123; qqmusic_key=offline")
        self.home = {"SVipPoolInfo": {"SVipPool": False, "SinglePrice": 0, "TenPrice": 0},
                     "StatusInfo": {"Status": 0}, "RemainDraws": 3}
        self.call = Mock(side_effect=[(0, self.home), (0, {"OrderID": "offline-order"}),
                                     (0, {"Cards": [{"ID": "offline-card"}], "RemainDraws": 2})])
        self.client._medal_call = self.call

    def test_default_never_uses_account_resources(self):
        with self.assertRaises(core.QQError):
            self.client.draw_card("123-1")
        self.call.assert_not_called()

    def test_normal_pool_uses_exactly_one_chance_without_purchase(self):
        out = self.client.draw_card("123-1", allow_existing_chances=True)
        self.assertEqual(out["drawn"], 1)
        self.assertEqual([c.args[1] for c in self.call.call_args_list],
                         ["GetCardHomepage", "GenerateOrderID", "DrawCard"])
        self.assertEqual(self.call.call_args.args[2], {
            "PoolID": "123-1", "Num": 1, "OrderID": "offline-order", "InviterEncUin": ""})

    def test_paid_missing_closed_or_empty_pool_stops_before_order(self):
        homes = [{}, {**self.home, "SVipPoolInfo": {"SVipPool": True}},
                 {**self.home, "SVipPoolInfo": {"SVipPool": "false"}},
                 {**self.home, "SVipPoolInfo": {"SVipPool": False}},
                 {**self.home, "SVipPoolInfo": {"SVipPool": False, "SinglePrice": 1, "TenPrice": 0}},
                 {**self.home, "StatusInfo": {"Status": 1}}, {**self.home, "RemainDraws": 0}]
        for home in homes:
            with self.subTest(home=home):
                self.call.reset_mock(side_effect=True)
                self.call.side_effect = [(0, home)]
                with self.assertRaises(core.QQError):
                    self.client.draw_card("123-1", allow_existing_chances=True)
                self.assertEqual(self.call.call_count, 1)

    def test_rejected_or_ambiguous_draw_is_never_retried(self):
        for result in [(8, {}), (0, {}), (0, {"Cards": [{}], "RemainDraws": 3})]:
            self.call.reset_mock(side_effect=True)
            self.call.side_effect = [(0, self.home), (0, {"OrderID": "offline-order"}), result]
            with self.assertRaises(core.QQError):
                self.client.draw_card("123-1", allow_existing_chances=True)
            self.assertEqual(self.call.call_count, 3)


class ConfigAndDispatchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(core.Task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}))
        self.enterContext(patch.object(core.Task, '_run_luckgod', return_value={'state': 'completed'}))
        self.gold = patch.object(core.Task, '_run_golden_egg', return_value={
            'state': 'already_signed', 'changed': False, 'verified': True}).start()
        self.collect = patch('modules.qq_tasks.card_collect.claim_available', return_value={
            'ok': True, 'claimed': [], 'pending': 0, 'msg': 'no collect rewards'}).start()
        self.addCleanup(patch.stopall)

    def test_december_run_reconciles_medal_extra_and_card_failure_counts(self):
        client = Mock()
        client.medals.return_value = [{"id": "one", "name": "所选歌手"},
                                      {"id": "two", "name": "未选歌手"}]
        client.sign_status.return_value = {"signed": True, "continue_days": 2}
        client.medal_status.return_value = {"signed": True}
        client.task_list.return_value = (
            [task("medal_card_draw_card", Status=2, BtnJumpURL=CARD_URL)] +
            [task(Status=2, TaskID=f"done-{i}") for i in range(13)] +
            [task("buy_product_singer", TaskID=f"paid-{i}") for i in range(13)] +
            [task(kind, Title=kind) for kind in ("watch_ads_new", "watch_ads_blind_box_singer",
                                                "listen_song", "mp_reward_light", "ai_sing_singer")] +
            [task("farm_game_plant_fan_flower", Title="乐迷花", TotalTimes=3, BtnJumpURL=FARM_URL),
             task("mini_game_singer", Title="翻卡挑战", TaskID="flip", BtnJumpURL=FLIP_URL,
                  ExtInfoStr='{"PlayedCount":3,"TotalPlayCount":6}'),
             task("mini_game_singer", Title="合成挑战", TaskID="merge", BtnJumpURL=MERGE_URL)])
        client.extra_tasks.return_value = [task("second_click_ads_singer", TaskID=f"extra-{i}",
                                                Title="二次激励") for i in range(6)] + [
            task(kind, Title="") for kind in core.EXTRA_API_TASK_TYPES]
        client.report_task.side_effect = [(False, 20555)] * 2 + [(False, 10014)] * 3
        client.report_share.return_value = (False, 20555)
        client.report_extra_task.return_value = (False, 10000)
        client.grow_free_fan_flowers.return_value = {"msg": "商店未确认可领的免费库存"}
        client.play_http_game.side_effect = [{"msg": "服务器确认获得 21 乐迷值", "played": 3},
                                             {"message": "今日免费体力已用完", "played": 0}]
        client.card_pool_signin.return_value = {"already": True}
        client.complete_card_pool_visits.return_value = {"ok": True, "done": 0}
        client.flip_card_challenge.return_value = {"played": 0}
        client.match_card_challenge.side_effect = core.QQError("卡了个卡入口版本变化，未开局")
        client.miner_challenge.return_value = {"ok": True, "played": 0, "verified": True,
                                               "msg": "星光矿工当前免费体力为 0"}
        config = {**core.DEFAULT_MUSIC, "cookie": "offline", "medal_selected_ids": ["one"],
                  "family_id": "offline", "card_draw_enable": True, "farm_rewards_enable": False}
        job, skipped = core.Task(), {"done": 0, "skipped": 1, "fail": 0}
        tree = {"state": "claimed", "verified": True, "readback": {"unit": "water", "inventory_delta": 50}}
        with (patch.object(core, "MusicClient", return_value=client), patch.object(core.time, "sleep"),
              patch.object(core, "load_state", return_value={}), patch.object(core, "save_state"),
              patch.object(job, "_run_moneytree", return_value=tree),
              patch.object(job, "_run_lottery", return_value=skipped),
              patch.object(job, "_run_redpack", return_value=skipped),
              patch.object(job, "_run_family", return_value=skipped)):
            job._run(config)
        # Ordinary golden-egg and luckgod branches have no new work in this fixture.
        self.assertEqual([job.summary[k] for k in ("done", "skipped", "fail")], [1, 30, 1])
        client.report_task.assert_not_called()
        client.report_share.assert_not_called()
        client.report_extra_task.assert_not_called()
        selected, unselected = job.summary["medal"]["medals"]
        self.assertEqual([selected[k] for k in ("task_done", "task_total", "task_fail", "extra_fail")],
                         [14, 35, 0, 0])
        self.assertTrue(unselected["unselected"])
        client.medal_status.assert_called_once_with("one")
        client.draw_card.assert_not_called()
        logs = "\n".join(row["m"] for row in job.logs)
        self.assertIn("所选歌手今天已签到 1/1", logs)
        self.assertIn("水滴 +50", logs)
        self.assertIn("21 乐迷值。勋章进度 3/6", logs)
        self.assertIn("核对新老用户资格", logs)
        for label in ("watch_ads_new", "翻卡挑战", "合成挑战", "乐迷花", "listen_song"):
            self.assertEqual(logs.count(label), 1)
        self.assertIn("本次完成 1 · 失败 1 · 跳过 30", logs)

    def test_medal_results_preserve_every_detail_beyond_the_first_six(self):
        categories = {
            "remaining": ("info", "已选任务未完成"),
            "failed": ("warn", "处理失败"),
            "pending": ("info", "已处理但任务尚未完成"),
            "manual": ("info", "当前自动流程未完成"),
            "paid": ("info", "付费任务已跳过"),
            "unavailable": ("info", "任务暂未开放"),
        }
        details = {key: [f"{key}-任务-{index}" for index in range(15)]
                   for key in categories}
        result = {"total": 30, "done": 0, "auto": 0, "skipped": 15,
                  "unfinished": 30, "unselected": 0, "fail": 15,
                  "verify_error": "", "tasks": [], "card_pools": [], **details}
        client = Mock()
        client.medals.return_value = [{"id": "one", "name": "测试歌手"}]
        client.medal_status.return_value = {"signed": True}
        job = core.Task()
        with patch.object(core, "MusicClient", return_value=client), \
                patch.object(core, "load_state", return_value={}), \
                patch.object(core, "complete_medal_tasks", return_value=result):
            summary = job._run_medals("offline")
        messages = {row["m"]: row["l"] for row in job.logs}
        for key, (level, label) in categories.items():
            for detail in details[key]:
                with self.subTest(category=key, detail=detail):
                    self.assertEqual(messages[f"测试歌手：{label} {detail}"], level)
        self.assertEqual(summary["fail"], 15)
        self.assertEqual(summary["medals"][0]["task_failed"], details["failed"])
        self.assertEqual(summary["medals"][0]["task_pending"], details["pending"])

    def test_card_signin_runs_alone_without_signing_unselected_medals(self):
        cfg = {**core.DEFAULT_MUSIC, "cookie": "uin=123; qqmusic_key=offline",
               "sign_enable": False, "medal_enable": False, "card_pool_enable": True,
               "medal_selected_ids": ["one"]}
        client = Mock()
        client.medals.return_value = [{"id": "one", "name": "A"}, {"id": "two", "name": "B"}]
        client.task_list.return_value = [task("medal_card_draw_card", BtnJumpURL=CARD_URL)]
        client.card_pool_signin.return_value = {"ok": True, "signed": True, "already": False}
        job = core.Task()
        with patch.object(core, "load_music", return_value=cfg), \
             patch.object(core, "load_state", return_value={"medal": {"existing": True}}), \
             patch.object(core, "save_state") as save, \
             patch.object(core, "MusicClient", return_value=client), patch.object(core.time, "sleep"), \
             patch.object(job, "_run_moneytree", return_value={"state": "not_available"}):
            job._run()
        client.task_list.assert_called_once_with("one")
        client.card_pool_signin.assert_called_once_with("123-1")
        client.sign.assert_not_called()
        client.medal_sign.assert_not_called()
        client.draw_card.assert_not_called()
        client.flip_card_challenge.assert_not_called()
        client.complete_card_pool_visits.assert_not_called()
        client.match_card_challenge.assert_not_called()
        self.assertEqual(save.call_args.args[0]["medal"], {"existing": True})
        self.assertEqual(job.summary["card_pool"]["done"], 1)

    def test_card_discovery_error_is_recorded_as_failure_not_empty_success(self):
        cfg = {**core.DEFAULT_MUSIC, "cookie": "uin=123; qqmusic_key=offline",
               "sign_enable": False, "medal_enable": False, "card_pool_enable": True,
               "medal_selected_ids": ["one"]}
        client = Mock()
        client.medals.return_value = [{"id": "one", "name": "A"}]
        client.task_list.side_effect = core.QQError("offline")
        job = core.Task()
        with patch.object(core, "load_music", return_value=cfg), \
             patch.object(core, "load_state", return_value={}), patch.object(core, "save_state"), \
             patch.object(core, "MusicClient", return_value=client), \
             patch.object(job, "_run_moneytree", return_value={"state": "not_available"}):
            job._run()
        client.card_pool_signin.assert_not_called()
        self.assertEqual(job.summary["card_pool"]["fail"], 1)
        self.assertEqual(len(job.summary["card_pool"]["discovery_errors"]), 1)

    def test_card_pool_http_games_require_all_free_mode(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                client = Mock()
                client.card_pool_signin.return_value = {"ok": True, "already": True}
                client.flip_card_challenge.return_value = {"ok": True, "played": 0,
                                                           "msg": "今日免费次数已用完"}
                client.complete_card_pool_visits.return_value = {
                    "ok": True, "done": 0, "pending": 0}
                client.match_card_challenge.return_value = {"ok": True, "played": 0}
                with patch.object(core, "MusicClient", return_value=client), \
                     patch.object(core.time, "sleep"):
                    result = core.Task()._run_card_pools("offline", ["123-1"],
                                                        play_free_games=enabled)
                if enabled:
                    client.flip_card_challenge.assert_called_once_with("123-1")
                    client.complete_card_pool_visits.assert_called_once_with("123-1")
                    client.match_card_challenge.assert_called_once_with("123-1")
                else:
                    client.flip_card_challenge.assert_not_called()
                    client.complete_card_pool_visits.assert_not_called()
                    client.match_card_challenge.assert_not_called()
                self.assertEqual(result["fail"], 0)

    def test_card_pool_visits_count_only_confirmed_progress_and_keep_flip_independent(self):
        cases = [
            ({"ok": True, "done": 1, "pending": 0}, 1, 0),
            ({"ok": True, "done": 0, "pending": 1}, 0, 0),
            ({"ok": False, "done": 1, "pending": 1}, 1, 1),
            (core.QQError("访问未确认"), 0, 1),
        ]
        for visits, done, failed in cases:
            with self.subTest(visits=visits):
                client = Mock()
                client.card_pool_signin.return_value = {"ok": True, "already": True}
                client.flip_card_challenge.return_value = {"ok": True, "played": 0}
                client.match_card_challenge.return_value = {"ok": True, "played": 0}
                if isinstance(visits, Exception):
                    client.complete_card_pool_visits.side_effect = visits
                else:
                    client.complete_card_pool_visits.return_value = visits
                with patch.object(core, "MusicClient", return_value=client), \
                     patch.object(core.time, "sleep"):
                    result = core.Task()._run_card_pools(
                        "offline", ["123-1"], play_free_games=True)
                self.assertEqual(result["done"], done)
                self.assertEqual(result["fail"], failed)
                self.assertEqual(result["pending"], visits.get("pending", 0)
                                 if isinstance(visits, dict) else 0)
                self.assertEqual(result["skipped"], 3)
                client.flip_card_challenge.assert_called_once_with("123-1")
                client.match_card_challenge.assert_called_once_with("123-1")

    def test_match_card_counts_only_verified_cleared_games_and_keeps_uncertainty(self):
        uncertain = core.QQError("本局尚未确认")
        uncertain.changed = True
        uncertain.readback = {"balance": 28, "remaining": 1}
        cases = [
            ({"ok": True, "played": 1, "verified": True, "cleared": True}, 1, 0, 0),
            ({"ok": False, "played": 1, "verified": True, "cleared": False}, 0, 1, 1),
            ({"ok": True, "played": 1, "verified": False, "cleared": True}, 0, 0, 1),
            ({"ok": True, "played": 0, "pending": 1}, 0, 0, 1),
            (uncertain, 0, 1, 1),
        ]
        for match, done, failed, pending in cases:
            with self.subTest(match=match):
                client = Mock()
                client.card_pool_signin.return_value = {"ok": True, "already": True}
                client.complete_card_pool_visits.return_value = {"ok": True, "done": 0}
                client.flip_card_challenge.return_value = {"ok": True, "played": 0}
                if isinstance(match, Exception):
                    client.match_card_challenge.side_effect = match
                else:
                    client.match_card_challenge.return_value = match
                with patch.object(core, "MusicClient", return_value=client), \
                     patch.object(core.time, "sleep"):
                    result = core.Task()._run_card_pools(
                        "offline", ["123-1"], play_free_games=True)
                self.assertEqual((result["done"], result["fail"], result["pending"]),
                                 (done, failed, pending))
                if isinstance(match, Exception):
                    self.assertEqual(result["pools"][0]["match"]["readback"], match.readback)

    def test_match_card_still_runs_after_independent_flip_failure(self):
        client = Mock()
        client.card_pool_signin.return_value = {"ok": True, "already": True}
        client.complete_card_pool_visits.return_value = {"ok": True, "done": 0}
        client.flip_card_challenge.side_effect = core.QQError("翻卡未确认")
        client.match_card_challenge.return_value = {
            "ok": True, "played": 1, "verified": True, "cleared": True, "earned": 5}
        with patch.object(core, "MusicClient", return_value=client), patch.object(core.time, "sleep"):
            result = core.Task()._run_card_pools("offline", ["123-1"], play_free_games=True)
        self.assertEqual((result["done"], result["fail"]), (1, 1))
        client.match_card_challenge.assert_called_once_with("123-1")

    def test_match_card_wrapper_preserves_safe_uncertain_write_readback(self):
        from modules.qq_tasks import match_card_game
        error = match_card_game.MatchCardGameError(
            "本局未确认", changed=True, readback={"balance": 28, "remaining": 1})
        with patch.object(match_card_game, "play_free_match_card_game", side_effect=error) as play:
            with self.assertRaises(core.QQError) as raised:
                core.MusicClient("uin=123; qqmusic_key=offline").match_card_challenge("123-1")
        self.assertTrue(raised.exception.changed)
        self.assertEqual(raised.exception.readback, error.readback)
        play.assert_called_once()

    def test_validated_config_roundtrip_keeps_manual_selection_and_new_fields(self):
        from modules.account_center import cookies as cookie_accounts
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(core, "MUSIC_CONFIG", Path(temp) / "music.json"), \
                patch.object(cookie_accounts, "STORE_PATH", Path(temp) / "accounts.json"):
            cfg = {**core.DEFAULT_MUSIC, "cookie": "uin=123; qqmusic_key=offline",
                   "auto_all_free": False, "medal_task_types": ["mini_game"],
                   "medal_selected_ids": ["one"], "schedule_enabled": True, "schedule_time": "23:45"}
            core.save_music(cfg)
            self.assertEqual(core.load_music(), cfg)
            for extra in ({"schedule_time": "25:00"}, {"auto_all_free": "false"},
                          {"card_draw_enable": 1}, {"schedule_enabled": 1},
                          {"moneytree_enable": 1}, {"farm_harvest_enable": 1}, {"farm_rewards_enable": "yes"}):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    core.save_music({**cfg, **extra})
            self.assertEqual(core.load_music(), cfg)
            self.assertEqual(len(cookie_accounts.list_accounts("qq_music")["accounts"]), 1)
            self.assertEqual(cookie_accounts.get_credentials("qq_music").get("cookie"),
                             "uin=123; qqmusic_key=offline")

    def test_auto_mode_discovers_new_types_but_keeps_artist_selection(self):
        for automatic, expected in ((True, None), (False, ["page_browsed"])):
            cfg = {**core.DEFAULT_MUSIC, "cookie": "uin=123; qqmusic_key=offline",
                   "auto_all_free": automatic, "medal_task_types": ["page_browsed"],
                   "medal_selected_ids": ["one"], "card_draw_enable": True}
            job = core.Task()
            with patch.object(core, "load_music", return_value=cfg), \
                 patch.object(core, "load_state", return_value={}), \
                 patch.object(core, "save_state"), \
                 patch.object(core.MusicClient, "sign_status", return_value={"signed": True, "continue_days": 1}), \
                 patch.object(job, "_run_moneytree", return_value={"state": "not_available"}), \
                 patch.object(job, "_run_medals", return_value={}) as run:
                job._run()
            self.assertTrue(job.done)
            run.assert_called_once_with(cfg["cookie"], True, expected, ["one"], allow_card_draw=True,
                                        allow_farm_harvest=False, farm_rewards=True, monthly_rewards=automatic)


class ExtraTaskSourceTests(unittest.TestCase):
    def test_extra_tasks_reads_from12_limited_surprise_and_pickone(self):
        tag12 = task("second_click_ads_singer", TaskID="from12", TotalTimes=5)
        surprise = task("extra_download_watch_ads", TaskID="surprise", TotalTimes=3)
        pick = task("watch_ad_pick_one_reward", TaskID="pick", TotalTimes=4)
        calls = []

        def fake_call(module, method, param):
            calls.append((module, method, deepcopy(param)))
            if method == "GetTaskInfo":
                if param.get("From") == 12:
                    return 0, {"Info": deepcopy(tag12)}
                return 0, {"Info": None}
            if method == "GetExtraTaskInfo":
                return 0, {"Detail": [{"TaskList": [deepcopy(surprise)]}]}
            if method == "GetWatchAdPickOneModule":
                return 0, {"WatchAdTask": deepcopy(pick)}
            raise AssertionError(method)

        client = object.__new__(core.MusicClient)
        client.cookie = "uin=123; qqmusic_key=offline"
        client._medal_call = fake_call
        rows = client.extra_tasks("1")
        self.assertEqual([r["TaskID"] for r in rows],
                         ["from12", "surprise", "pick"])
        self.assertIn(("music.medalHall.MedalTaskSrv", "GetTaskInfo",
                       {"From": 12, "GroupKeyType": 1, "GroupKey": "1"}), calls)
        self.assertIn(("music.medalHall.MedalExtraTaskSrv", "GetExtraTaskInfo",
                       {"MedalID": "1", "ModuleIDs": [1]}), calls)
        self.assertIn(("music.medalHall.MedalExtraTaskSrv",
                       "GetWatchAdPickOneModule", {"MedalID": "1"}), calls)

    def test_restricted_extra_tasks_never_send_a_blank_token_or_a_main_report(self):
        rows = [task(kind) for kind in core.EXTRA_API_TASK_TYPES + ("second_click_ads_singer",)]
        client = client_for([task("sign_in")])
        client.extra_tasks.return_value = rows
        result = core.complete_medal_tasks(client, "1")
        self.assertEqual(len(result["manual"]), len(rows))
        self.assertEqual(result["failed"], [])
        self.assertEqual(result["auto"], 0)
        client.extra_tasks.assert_called_once_with("1")
        client.report_task.assert_not_called()
        client.report_extra_task.assert_not_called()
        client.report_share.assert_not_called()

    def test_client_only_task_stays_on_server_progress_even_if_the_title_suggests_free(self):
        for kind in core.CLIENT_VIDEO_TYPES | set(core.EXTRA_API_TASK_TYPES):
            row = task(kind, Title="免费领取", NeedReportCondition=1)
            self.assertFalse(core._attempt_report_only(row))
            self.assertEqual(core._task_capability(row)[0], "manual")
            self.assertEqual(core._task_capability(dict(row, Title="购买"))[0], "paid")

    def test_card_pool_visit_wrapper_merges_type2_report_result(self):
        from modules.qq_tasks import card_tasks
        client = object.__new__(core.MusicClient)
        client.cookie = "uin=123; qqmusic_key=offline"
        with patch.object(card_tasks, "complete_free_card_visits", return_value={
                "ok": True, "attempted": 0, "done": 0, "pending": 0,
                "verified": True, "changed": False, "balance_after": 28,
                "errors": [], "msg": "visit"}), \
             patch.object(card_tasks, "complete_free_card_ad_reports", return_value={
                "ok": True, "attempted": 3, "done": 1, "pending": 0,
                "verified": True, "changed": True, "balance_after": 31,
                "errors": [], "msg": "ad"}) as reports:
            merged = client.complete_card_pool_visits("123-1")
        reports.assert_called_once_with(client, "123-1")
        self.assertEqual((merged["attempted"], merged["done"], merged["pending"]),
                         (3, 1, 0))
        self.assertEqual(merged["balance_after"], 31)
        self.assertTrue(merged["changed"])
        self.assertEqual(merged["msg"], "visit；ad")


if __name__ == "__main__":
    unittest.main()
