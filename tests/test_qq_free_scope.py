"""Offline coverage of free-task scope and the default HTTP-only boundary."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from modules.qq_tasks import core


def task(kind, identifier, **extra):
    return {"TaskType": kind, "TaskID": identifier, "Title": "免费任务",
            "AchievedTimes": 0, "TotalTimes": 1, "Status": 0,
            "ExtInfoStr": "private-proof-" + str(identifier), **extra}


def client_for(main, extra=()):
    client = Mock(spec=core.MusicClient)
    client.task_list.side_effect = lambda _mid: deepcopy(main)
    client.extra_tasks.side_effect = lambda _mid: deepcopy(list(extra))
    return client


class FreeScopeTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch.object(core.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def test_ads_and_ad_extra_chances_remain_in_the_free_scope(self):
        main = [task("watch_ads_new", 91), task("mp_reward_light", 92),
                task("open_supvip", 93, Title="开通超会")]
        extra = [task("second_click_ads_singer", 94),
                 task("watch_ad_pick_one_reward", 95)]
        client = client_for(main, extra)
        result = core.complete_medal_tasks(client, "1")
        pending = result["free_pending"]
        self.assertEqual((pending["total"], pending["client_required"]), (4, 4))
        self.assertEqual(len(pending["main"]), 2)
        self.assertEqual(len(pending["extra"]), 2)
        self.assertEqual(result["done"], 0)
        self.assertEqual((result["auto"], result["fail"]), (0, 0))
        self.assertNotIn("open_supvip", str(pending))
        self.assertTrue(all(row["free"] for row in result["tasks"][:2]))
        client.report_task.assert_not_called()
        client.report_share.assert_not_called()
        client.visit_task.assert_not_called()
        client.miner_challenge.assert_not_called()

    def test_all_known_client_ads_respect_verified_deluxe_box_entitlement(self):
        for kind in core.CLIENT_VIDEO_TYPES:
            with self.subTest(kind=kind):
                view = core._task_view(task(kind, kind))
                self.assertTrue(view["free"])
                self.assertTrue(view["client_required"])
                self.assertFalse(view["done"])
                self.assertFalse(view["auto"])
                member = core._task_view(task(kind, kind, SuperBoxOnly=True, _SuperBoxEnabled=False))
                self.assertFalse(member["free"])
                self.assertEqual(member["capability"], "paid")
                owned = core._task_view(task(kind, kind, SuperBoxOnly=True, _SuperBoxEnabled=True))
                self.assertTrue(owned["free"])
                self.assertTrue(owned["client_required"])
                self.assertFalse(owned["auto"])
                unknown = core._task_view(task(kind, kind, SuperBoxOnly=True))
                self.assertTrue(unknown["free"])
                self.assertEqual(unknown["capability"], "manual")

    def test_pending_extra_views_do_not_expose_task_ids_or_proofs(self):
        shared = task("watch_ads_new", "private-main-id")
        extras = [deepcopy(shared), task("second_click_ads_singer", "private-extra-id-1"),
                  task("second_click_ads_singer", "private-extra-id-2")]
        result = core.complete_medal_tasks(client_for([shared], extras), "1")
        pending = result["free_pending"]
        self.assertEqual(pending["total"], 3)
        self.assertEqual(len(pending["extra"]), 2)
        for secret in ("private-main-id", "private-extra-id", "private-proof", "ExtInfoStr", "url"):
            self.assertNotIn(secret, str(pending))

    def test_explicit_task_selection_is_preserved(self):
        main = [task("watch_ads_new", 91), task("listen_song", 92)]
        extras = [task("second_click_ads_singer", 93)]
        for selected, expected in (([], 0), (["watch_ads_new"], 1), (None, 3)):
            with self.subTest(selected=selected):
                out = core.complete_medal_tasks(client_for(main, extras), "1", selected)
                self.assertEqual(out["free_pending"]["total"], expected)

    def test_completed_unavailable_and_failed_reads_keep_their_actual_status(self):
        main = [task("watch_ads_new", 91, Status=2, AchievedTimes=1),
                task("listen_song", 92, BtnState=1)]
        client = client_for(main)
        result = core.complete_medal_tasks(client, "1")
        pending = result["free_pending"]
        self.assertEqual(pending["total"], 1)
        self.assertEqual(pending["main"][0]["type"], "listen_song")
        self.assertEqual(result["done"], 1)
        self.assertEqual(result["auto"], 0)
        client.task_list.side_effect = [main, core.QQError("read failed"), core.QQError("read failed")]
        uncertain = core.complete_medal_tasks(client, "1")["free_pending"]
        self.assertFalse(uncertain["main"][0]["verified"])

    def test_extra_completion_is_removed_only_after_same_task_readback(self):
        extra = task("watch_ads_lottery", 95)
        client = client_for([])
        client.extra_tasks.side_effect = [[extra], [{**extra, "Status": 2, "AchievedTimes": 1}]]
        client.report_share.return_value = True, 0
        result = core.complete_medal_tasks(client, "1")
        self.assertEqual(result["free_pending"]["total"], 0)
        self.assertEqual(result["extra_auto"], 1)
        self.assertEqual(result["done"], 0)

    def test_declared_extra_page_visits_use_the_real_visit_then_report(self):
        extra = task("page_browsed", 95, NeedReportCondition=1, BtnJumpURL="https://y.qq.com/activity/")
        client = client_for([])
        client.extra_tasks.side_effect = [[extra], [{**extra, "Status": 2, "AchievedTimes": 1}]]
        client.report_task.return_value = True, 0
        result = core.complete_medal_tasks(client, "1", ["page_browsed"])
        client.visit_task.assert_called_once_with(extra)
        client.report_task.assert_called_once_with("1", extra)
        client.report_share.assert_not_called()
        self.assertEqual((result["total"], result["done"], result["extra_auto"]), (0, 0, 1))
        self.assertEqual(result["free_pending"]["total"], 0)

    def test_unknown_extra_free_tasks_are_visible_without_inventing_actions(self):
        client = client_for([], [task("future_free_action", 101)])
        result = core.complete_medal_tasks(client, "1")
        self.assertEqual(result["free_pending"]["total"], 1)
        self.assertEqual(result["free_pending"]["extra"][0]["type"], "future_free_action")
        client.visit_task.assert_not_called()
        client.report_task.assert_not_called()
        client.report_share.assert_not_called()

    def test_paid_extra_page_and_linkless_extra_browse_never_open_or_report(self):
        extras = [task("page_browsed", 101, NeedReportCondition=1,
                       BtnJumpURL="https://pay.qq.com/checkout/"),
                  task("page_browsed", 102, BtnJumpURL="qqmusic://activity")]
        client = client_for([], extras)
        result = core.complete_medal_tasks(client, "1")
        self.assertEqual(result["free_pending"]["total"], 1)
        self.assertEqual(len(result["paid"]), 1)
        client.visit_task.assert_not_called()
        client.report_task.assert_not_called()
        client.report_share.assert_not_called()


class HttpOnlyTests(unittest.TestCase):
    def setUp(self):
        patch.object(core.Task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}).start()
        patch.object(core.Task, '_run_luckgod', return_value={'state': 'completed'}).start()
        patch.object(core.Task, '_run_golden_egg', return_value={
            'state': 'already_signed', 'changed': False, 'verified': True}).start()
        self.addCleanup(patch.stopall)

    def test_browser_settings_do_not_gate_or_change_http_free_game_mode(self):
        missing = object()
        for mode, browser in ((missing, True), (True, True), (0, True),
                              (False, False), (False, True)):
            with self.subTest(mode=mode, browser=browser):
                config = {**core.DEFAULT_MUSIC, "cookie": "offline", "sign_enable": False,
                          "moneytree_enable": False, "medal_enable": False,
                          "miner_browser_enable": browser, "medal_selected_ids": ["one"],
                          "lottery_enable": False, "redpack_enable": False, "family_enable": False}
                if mode is missing:
                    config.pop("http_only")
                else:
                    config["http_only"] = mode
                original = deepcopy(config)
                job = core.Task()
                with (patch.object(job, "_discover_card_pools", return_value=(["123-1"], [])),
                      patch.object(job, "_run_card_pools", return_value={}) as cards,
                      patch.object(core, "save_state"), patch.object(core, "load_state", return_value={}),
                      patch.object(core, "MusicClient") as client):
                    job._run_locked(config)
                # Medal task mode is disabled in this fixture. Browser settings
                # cannot enable any game and are never used to choose an adapter.
                self.assertIs(cards.call_args.kwargs["play_miner"], False)
                self.assertEqual(config, original)
                client.assert_not_called()

    def test_http_only_is_enabled_for_new_and_legacy_configuration(self):
        self.assertIs(core.DEFAULT_MUSIC["http_only"], True)

    def test_http_miner_is_selected_by_free_mode_with_browser_disabled(self):
        for free, tasks in ((True, True), (True, False), (False, True)):
            with self.subTest(free=free, tasks=tasks):
                config = {**core.DEFAULT_MUSIC, "cookie": "offline", "auto_all_free": free,
                          "medal_tasks_enable": tasks, "http_only": True,
                          "miner_browser_enable": False, "medal_selected_ids": ["one"],
                          "sign_enable": False, "moneytree_enable": False,
                          "lottery_enable": False, "redpack_enable": False, "family_enable": False}
                original = deepcopy(config)
                job = core.Task()
                with (patch.object(job, "_discover_card_pools", return_value=(["123-1"], [])),
                      patch.object(job, "_run_card_pools", return_value={}) as cards,
                      patch.object(job, "_run_medals", return_value={"card_pools": ["123-1"]}),
                      patch.object(core, "save_state"), patch.object(core, "load_state", return_value={})):
                    job._run_locked(config)
                self.assertIs(cards.call_args.kwargs["play_miner"], free and tasks)
                self.assertEqual(config, original)
