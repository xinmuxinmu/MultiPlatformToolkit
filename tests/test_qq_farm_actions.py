"""农场免费动作的离线验证；不读取真实账号或访问网络。"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
import base64
import hashlib
import hmac
import io
import json
import sys
import unittest
from unittest.mock import patch
import urllib.request
from urllib.parse import quote
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks.farm_actions import (FarmClient, FarmError, FARM_TASK_TYPE,
                                          _signature, parse_farm_target, run_free_farm,
                                          perform_free_farm, claim_free_daily_sign_in)


URL = "https://game.y.qq.com/tmegames/plantgrow_qm/index.html?starId=42"


def flower_config():
    return {"plants": {"plants": [{"pId": 212, "name": "乐迷花", "isOpen": 1,
            "hCnt": 1, "lvCoinPrice": "0", "kbPack": [], "adPack": [],
            "adPackNum": 0, "pT": 0, "baseT": "60", "scene": 1}]}}


def free_flower_item():
    return {"id": 99992, "name": "乐迷花", "oriId": 212, "goodType": 1,
            "buyType": 0, "isKb": False, "packId": "0", "adId": 0,
            "adWatchCount": 0, "lNum": 1, "num": 1, "dNum": 1,
            "alBuyNum": 0, "priceCoin": "1520", "priceKb": "10"}


def sign_in_page(now=1000, *, signed=True, count=1):
    today = datetime.fromtimestamp(now, timezone(timedelta(hours=8)))
    end = int((today.replace(hour=0, minute=0, second=0, microsecond=0)
               + timedelta(days=1)).timestamp())
    return {"year": today.year, "month": today.month, "currentDay": today.day,
            "serverTs": str(int(now)), "todayEndTs": str(end), "endTs": str(end),
            "todaySigned": signed, "signedCount": count, "adMultiplier": 2,
            "dayList": [{"day": today.day, "isSigned": signed, "canMakeup": False,
                         "rewardArr": [{"itemType": 104, "itemId": 1011,
                                        "itemNum": "1"}]}]}


class FakeFarm:
    def __init__(self):
        self.now = 1000
        self.singer = 42
        self.config = flower_config()
        self.seeds = [{"pId": 212, "bId": 2, "num": "1", "cts": [], "score": ""}]
        self.land = {"seq": 7, "pId": 0, "isUk": True, "lock": False, "cts": [],
                     "adPackId": 0, "packId": 0, "score": ""}
        self.calls = []
        self.fail_on = ""
        self.confirm_plant = self.confirm_harvest = True
        self.harvest_code = 0
        self.sleeps = []
        self.shop = {"seeds": [], "round": "700101"}
        self.confirm_claim = True
        self.sign_state = True
        self.sign_count = 1
        self.sign_page_override = {}
        self.confirm_sign_in = True
        self.sign_reward_override = None
        self.props = []
        self.confirm_stock = True

    def request(self, path, data):
        method = path.rsplit("/", 1)[-1]
        self.calls.append((method, deepcopy(data)))
        if self.fail_on == method:
            raise FarmError("请求结果未知")
        if method == "GetCurrentSinger":
            return {"singerId": self.singer}
        if method == "Cnf":
            conf = deepcopy(self.config)
            if isinstance(conf, dict):
                conf.update(propBoxCnfList={"propBoxCnfList": [
                    {"id": 1011, "rarity": 2, "nameCn": "优良道具箱"},
                    {"id": 1008, "rarity": 3, "nameCn": "稀有种子袋"}]},
                    propCnfList={"propCnfList": [{"id": 68, "rarity": 2}, {"id": 41, "rarity": 3}]})
            return conf
        if method == "PropList":
            return {"items": deepcopy(self.props)}
        if method == "SignInPage":
            page = sign_in_page(self.now, signed=self.sign_state, count=self.sign_count)
            page.update(deepcopy(self.sign_page_override))
            return page
        if method == "SignIn":
            next_count = self.sign_count + 1
            rewards = [{"itemType": 101, "itemId": 68, "itemNum": "1"}]
            if self.confirm_sign_in:
                self.sign_state, self.sign_count = True, next_count
            if self.confirm_stock:
                self.props = [{"id": 68, "num": "1", "lock": False}]
            return {"signedCount": next_count,
                    "rewardArr": deepcopy(self.sign_reward_override)
                    if self.sign_reward_override is not None else rewards}
        if method == "SeedList":
            return {"seeds": deepcopy(self.seeds)}
        if method == "ShopList":
            return deepcopy(self.shop)
        if method == "FreeBuy":
            if self.confirm_claim:
                self.seeds = [{"pId": 212, "bId": 2, "num": "1", "cts": [], "score": ""}]
                self.shop["seeds"][0].update(lNum=0, alBuyNum=1)
            return {"rewards": []}
        if method == "Lands":
            return {"lds": [deepcopy(self.land)]}
        if method == "Plant":
            if self.confirm_plant:
                self.land.update(pId=data["pId"], rd=data["rd"],
                                 begT=str(self.now), endT=str(self.now + 60))
                self.seeds[0]["num"] = "0"
            return {"land": deepcopy(self.land)}
        if method == "Tid":
            return {"tid": "server-provided-id"}
        if method == "Harvest":
            if self.confirm_harvest and not self.harvest_code:
                self.land["pId"] = 0
            return {"errCode": self.harvest_code, "land": deepcopy(self.land)}
        raise AssertionError(method)

    def writes(self):
        return [c for c in self.calls if c[0] in ("Plant", "Harvest", "FreeBuy", "SignIn")]

    def run(self, need=3):
        def sleep(seconds):
            self.sleeps.append(seconds)
            self.now += seconds
        return run_free_farm(self, 42, need, clock=lambda: self.now, sleep=sleep)


class FarmActionTests(unittest.TestCase):
    def test_season_reward_is_independent_and_does_not_complete_or_create_flowers(self):
        farm = FakeFarm()
        farm.seeds = []
        reward = {"state": "claimed", "claimed_tiers": 1,
                  "rewards": [{"itemType": 104, "itemId": 1018, "itemNum": 2}],
                  "changed": True, "verified": True}
        with patch("modules.qq_tasks.farm_rewards.claim_free_season_pass", return_value=reward) as claim:
            result = run_free_farm(farm, 42, 1, clock=lambda: farm.now,
                                   claim_season_rewards=True)
        claim.assert_called_once()
        self.assertTrue(result["changed"])
        self.assertEqual(result["season_pass"], reward)
        self.assertEqual((result["claimed"], result["planted"], result["harvested"]), (0, 0, 0))
        self.assertIn("免费通行证已领取 1 档", result["msg"])
        self.assertNotIn("done", result)
        self.assertEqual(farm.writes(), [])

    def test_season_preview_failure_preserves_existing_seed_growth(self):
        farm = FakeFarm()
        with patch("modules.qq_tasks.farm_rewards.claim_free_season_pass",
                   side_effect=FarmError("预检失败")):
            def sleep(seconds):
                farm.now += seconds
            result = run_free_farm(farm, 42, 1, clock=lambda: farm.now, sleep=sleep,
                                   claim_season_rewards=True)
        self.assertEqual(result["season_pass"]["state"], "failed")
        self.assertEqual((result["planted"], result["harvested"]), (1, 1))

    def test_uncertain_season_claim_stops_before_planting_and_is_not_retried(self):
        farm = FakeFarm()
        error = FarmError("免费通行证结果尚未确认", changed=True)
        with patch("modules.qq_tasks.farm_rewards.claim_free_season_pass",
                   side_effect=error) as claim, self.assertRaises(FarmError) as caught:
            run_free_farm(farm, 42, 1, clock=lambda: farm.now, claim_season_rewards=True)
        self.assertIs(caught.exception, error)
        claim.assert_called_once()
        self.assertEqual(farm.writes(), [])
        self.assertNotIn("Lands", [c[0] for c in farm.calls])

    def test_production_farm_does_not_retry_unconfirmed_season_reward_path(self):
        with patch("modules.qq_tasks.farm_actions.FarmClient") as client_class, patch(
                "modules.qq_tasks.farm_actions.run_free_farm", return_value={"ok": True}) as run:
            client = type("Client", (), {"cookie": "test-cookie"})()
            task = {"TaskType": FARM_TASK_TYPE, "BtnJumpURL": URL,
                    "TotalTimes": 3, "AchievedTimes": 2}
            self.assertEqual(perform_free_farm(client, task), {"ok": True})
        run.assert_called_once_with(client_class.return_value, 42, 1,
                                    claim_quest_rewards=True, allow_harvest=False)

    def test_confirmed_quest_reward_is_independent_of_flower_completion(self):
        farm = FakeFarm()
        farm.seeds = []
        reward = {"state": "claimed", "claimed_tasks": 1,
                  "rewards": [{"itemType": 2, "itemId": 886, "itemNum": 10},
                              {"itemType": 2, "itemId": 1014, "itemNum": 10}],
                  "changed": True, "verified": True}
        with patch("modules.qq_tasks.farm_quests.claim_free_quests", return_value=reward) as claim:
            result = run_free_farm(farm, 42, 1, clock=lambda: farm.now,
                                   claim_quest_rewards=True)
        claim.assert_called_once_with(farm, 42)
        self.assertEqual(result["farm_quest"], reward)
        self.assertTrue(result["changed"])
        self.assertIn("10 金币、10 应援棒", result["msg"])
        self.assertEqual(result["harvested"], 0)
        self.assertNotIn("done", result)
        self.assertEqual(farm.writes(), [])

    def test_failed_quest_precheck_does_not_block_existing_free_seed(self):
        farm = FakeFarm()
        with patch("modules.qq_tasks.farm_quests.claim_free_quests",
                   side_effect=FarmError("预检失败")):
            def sleep(seconds):
                farm.now += seconds
            result = run_free_farm(farm, 42, 1, clock=lambda: farm.now, sleep=sleep,
                                   claim_quest_rewards=True)
        self.assertEqual(result["farm_quest"]["state"], "failed")
        self.assertEqual(result["harvested"], 1)

    def test_uncertain_quest_write_stops_before_other_farm_writes(self):
        farm = FakeFarm()
        with patch("modules.qq_tasks.farm_quests.claim_free_quests",
                   side_effect=FarmError("领奖未确认", changed=True)), self.assertRaises(FarmError) as caught:
            run_free_farm(farm, 42, 1, clock=lambda: farm.now, claim_quest_rewards=True)
        self.assertTrue(caught.exception.changed)
        self.assertEqual(farm.writes(), [])
        self.assertNotIn("Lands", [method for method, _ in farm.calls])

    def test_confirmed_quest_reward_survives_later_growth_failure_in_log(self):
        farm = FakeFarm()
        farm.fail_on = "Lands"
        reward = {"state": "claimed", "claimed_tasks": 1,
                  "rewards": [{"itemType": 2, "itemId": 886, "itemNum": 20},
                              {"itemType": 2, "itemId": 1014, "itemNum": 10}],
                  "changed": True, "verified": True}
        with patch("modules.qq_tasks.farm_quests.claim_free_quests", return_value=reward), self.assertRaises(FarmError) as caught:
            run_free_farm(farm, 42, 1, clock=lambda: farm.now, claim_quest_rewards=True)
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.farm_quest, reward)
        self.assertIn("20 金币、10 应援棒", str(caught.exception))

    def test_free_sign_in_only_claims_base_reward_and_reads_back(self):
        farm = FakeFarm()
        farm.sign_state, farm.sign_count = False, 0
        result = claim_free_daily_sign_in(farm, 42, clock=lambda: farm.now)
        self.assertEqual(result, {"state": "signed", "rewards": [
            {"itemType": 101, "itemId": 68, "itemNum": 1}]})
        self.assertEqual(farm.calls, [("GetCurrentSinger", {}), ("SignInPage", {}),
                                      ("Cnf", {"vPlant": 0, "vBase": 0}), ("PropList", {}),
                                      ("GetCurrentSinger", {}), ("SignIn", {}), ("SignInPage", {}),
                                      ("GetCurrentSinger", {}), ("PropList", {})])

    def test_free_sign_in_already_signed_does_not_write(self):
        farm = FakeFarm()
        result = claim_free_daily_sign_in(farm, 42, clock=lambda: farm.now)
        self.assertEqual(result, {"state": "already_signed", "rewards": []})
        self.assertEqual(farm.writes(), [])

    def test_unverified_sign_in_is_not_automatically_attempted_without_seed(self):
        farm = FakeFarm()
        farm.sign_state, farm.sign_count = False, 0
        farm.seeds = []
        result = farm.run(need=1)
        self.assertFalse(result["changed"])
        self.assertEqual((result["claimed"], result["planted"], result["harvested"]), (0, 0, 0))
        self.assertEqual(result["farm_sign_in"]["state"], "not_checked")
        self.assertEqual(farm.writes(), [])
        self.assertNotIn("SignInPage", [c[0] for c in farm.calls])

    def test_sign_in_wrong_singer_stops_before_reading_or_writing(self):
        farm = FakeFarm()
        farm.singer = 43
        with self.assertRaises(FarmError):
            claim_free_daily_sign_in(farm, 42, clock=lambda: farm.now)
        self.assertEqual(farm.calls, [("GetCurrentSinger", {})])

    def test_sign_in_stale_or_inconsistent_page_never_writes(self):
        overrides = ({"year": 2026}, {"serverTs": "0"}, {"todayEndTs": "0"},
                     {"endTs": "0"}, {"todaySigned": 0}, {"signedCount": -1},
                     {"dayList": []}, {"dayList": [{"day": 1, "isSigned": True}]})
        for override in overrides:
            with self.subTest(override=override):
                farm = FakeFarm()
                farm.sign_state, farm.sign_count = False, 0
                farm.sign_page_override = override
                with self.assertRaises(FarmError) as caught:
                    claim_free_daily_sign_in(farm, 42, clock=lambda: farm.now)
                self.assertFalse(caught.exception.changed)
                self.assertEqual(farm.writes(), [])

    def test_sign_in_requires_explicit_base_reward_preview(self):
        for reward in (None, [], [{"itemType": True, "itemId": 1011, "itemNum": "1"}],
                       [{"itemType": 104, "itemId": 1011, "itemNum": "0"}]):
            farm = FakeFarm()
            farm.sign_state, farm.sign_count = False, 0
            page = sign_in_page(farm.now, signed=False, count=0)
            page["dayList"][0]["rewardArr"] = reward
            farm.sign_page_override = page
            with self.subTest(reward=reward), self.assertRaises(FarmError):
                claim_free_daily_sign_in(farm, 42, clock=lambda: farm.now)
            self.assertEqual(farm.writes(), [])

    def test_sign_in_unknown_response_or_unconfirmed_readback_is_not_retried(self):
        for mode in ("request", "readback", "rewards", "stock", "wrong_grade"):
            farm = FakeFarm()
            farm.sign_state, farm.sign_count = False, 0
            if mode == "request":
                farm.fail_on = "SignIn"
            elif mode == "readback":
                farm.confirm_sign_in = False
            elif mode == "stock":
                farm.confirm_stock = False
            elif mode == "wrong_grade":
                farm.sign_reward_override = [{"itemType": 101, "itemId": 41, "itemNum": "1"}]
            else:
                farm.sign_reward_override = [{"itemType": 104, "itemId": 1011, "itemNum": "2"}]
            with self.subTest(mode=mode), self.assertRaises(FarmError) as caught:
                claim_free_daily_sign_in(farm, 42, clock=lambda: farm.now)
            self.assertTrue(caught.exception.changed)
            self.assertEqual(farm.writes(), [("SignIn", {})])

    def test_free_seed_grows_without_attempting_unverified_sign_in(self):
        for mode in ("request", "date"):
            farm = FakeFarm()
            farm.sign_state, farm.sign_count = False, 0
            if mode == "request":
                farm.fail_on = "SignInPage"
            else:
                farm.sign_page_override = {"year": 2026}
            with self.subTest(mode=mode):
                result = farm.run(need=1)
                self.assertEqual(result["farm_sign_in"], {"state": "not_checked", "rewards": []})
                self.assertEqual((result["planted"], result["harvested"]), (1, 1))
                self.assertEqual([c[0] for c in farm.writes()], ["Plant", "Harvest"])
                self.assertNotIn("SignInPage", [c[0] for c in farm.calls])

    def test_unknown_sign_in_preserves_safe_failure_code_without_retry(self):
        farm = FakeFarm()
        farm.sign_state, farm.sign_count = False, 0
        request = farm.request
        def fail_sign_in(path, data):
            if path.endswith("/SignIn"):
                farm.calls.append(("SignIn", deepcopy(data)))
                raise FarmError("农场接口返回错误（code=5071），已停止本次动作",
                                error_source="api", error_code=5071)
            return request(path, data)
        farm.request = fail_sign_in
        with self.assertRaises(FarmError) as caught:
            claim_free_daily_sign_in(farm, 42, clock=lambda: farm.now)
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.error_source, "api")
        self.assertEqual(caught.exception.error_code, 5071)
        self.assertEqual(caught.exception.farm_sign_in["state"], "unconfirmed")
        self.assertEqual(caught.exception.farm_sign_in["rewards"], [])
        self.assertEqual(caught.exception.farm_sign_in["readback"], {
            "response_confirmed": False, "status_confirmed": False, "inventory_confirmed": False})
        self.assertIn("code=5071", str(caught.exception))
        self.assertEqual(farm.writes(), [("SignIn", {})])
        self.assertNotIn("Lands", [c[0] for c in farm.calls])

    def test_sign_in_transport_rejects_extra_params_makeup_and_bonus_methods(self):
        client = object.__new__(FarmClient)
        for method, params in (("SignIn", {"adMultiplier": 2}),
                               ("SignInPage", {"day": 1}),
                               ("SignInMakeup", {}), ("ClaimSignInProgress", {})):
            with self.subTest(method=method), self.assertRaises(FarmError):
                client.request("/game_smanor.Api/" + method, params)

    def test_season_transport_rejects_payment_or_extra_parameters_before_auth(self):
        client = object.__new__(FarmClient)
        cases = [("Activity", {}), ("Activity", {"aid": True}),
                 ("Activity", {"aid": -1.0}), ("PropList", {"open": True}),
                 ("WarehouseList", {"page": 1}),
                 ("SeasonPassRecharge", {"seasonId": 7})]
        for method, key in (("FlyFlowerInfo", "aid"),
                            ("SeasonPassInfo", "seasonId"),
                            ("SeasonPassRewards", "seasonId")):
            cases.extend((method, params) for params in
                         ({}, {key: True}, {key: 0}, {key: "7"},
                          {key: 7, "payState": True}, {key: 7, "price": 0}))
        for method, params in cases:
            with self.subTest(method=method, params=params), self.assertRaises(FarmError):
                client.request("/game_smanor.Api/" + method, params)

    def test_season_transport_only_signs_exact_supported_request(self):
        client = object.__new__(FarmClient)
        client.session = {"openid": "test-openid", "session_key": "c2VjcmV0"}
        cases = (("Activity", {"aid": -1}), ("FlyFlowerInfo", {"aid": 1}),
                 ("SeasonPassInfo", {"seasonId": 7}),
                 ("SeasonPassRewards", {"seasonId": 7}), ("PropList", {}),
                 ("WarehouseList", {}))
        for method, params in cases:
            with self.subTest(method=method), patch.object(client, "_post", return_value={}) as post:
                self.assertEqual(client.request("/game_smanor.Api/" + method, params), {})
                self.assertEqual(post.call_count, 1)
                args = post.call_args.args
                self.assertTrue(args[0].startswith(
                    "https://apigame.y.qq.com/game_smanor.Api/" + method + "?t="))
                self.assertEqual(args[1], params)

    def test_quest_transport_rejects_ads_payment_and_unverified_tasks_before_auth(self):
        client = object.__new__(FarmClient)
        claim = {"cateGoryType": 1, "activityType": 0, "seasonId": 0,
                 "questId": 16, "currentValue": 1, "round": "261129"}
        cases = [("/singer_fans.SingerFansApi/GetSupportHome", {"singerId": 42}),
                 ("/game_smanor.Api/RefreshItem", {"type": True}),
                 ("/game_smanor.Api/RefreshItem", {"type": 8, "ad": None}),
                 ("/game_smanor.Api/GetQuestList", {"cateGoryType": 2, "activityType": 1}),
                 ("/game_smanor.Api/GetQuestList", {"cateGoryType": True, "activityType": 0})]
        for key, value in (("cateGoryType", 3), ("activityType", 1), ("questId", 19),
                           ("currentValue", 2), ("seasonId", True), ("round", "２６１１２９"),
                           ("round", "261129\n"), ("ad", None)):
            cases.append(("/game_smanor.Api/QuestFinishReward", {**claim, key: value}))
        for path, params in cases:
            with self.subTest(path=path, params=params), self.assertRaises(FarmError):
                client.request(path, params)

    def test_quest_transport_signs_only_the_exact_verified_requests(self):
        client = object.__new__(FarmClient)
        client.session = {"openid": "test-openid", "session_key": "c2VjcmV0"}
        cases = [("/singer_fans.SingerFansApi/GetSupportHome", {}),
                 ("/game_smanor.Api/RefreshItem", {"type": 8}),
                 ("/game_smanor.Api/GetQuestList", {"cateGoryType": 1, "activityType": 0}),
                 ("/game_smanor.Api/GetQuestList", {"cateGoryType": 3, "activityType": 0}),
                 ("/game_smanor.Api/QuestFinishReward",
                  {"cateGoryType": 1, "activityType": 0, "seasonId": 0,
                   "questId": 16, "currentValue": 1, "round": "261129"}),
                 ("/game_smanor.Api/QuestFinishReward",
                  {"cateGoryType": 1, "activityType": 0, "seasonId": 0,
                   "questId": 17, "currentValue": 1, "round": "261129"})]
        cases.append(("/game_smanor.Api/QuestFinishReward",
                      {"cateGoryType": 1, "activityType": 0, "seasonId": 0,
                       "questId": 18, "currentValue": 1, "round": "261129"}))
        for path, params in cases:
            with self.subTest(path=path), patch.object(client, "_post", return_value={}) as post:
                self.assertEqual(client.request(path, params), {})
                self.assertEqual(post.call_count, 1)
                self.assertTrue(post.call_args.args[0].startswith("https://apigame.y.qq.com" + path + "?t="))
                self.assertEqual(post.call_args.args[1], params)

    def test_official_target_and_nested_url(self):
        for url in (URL, "qqmusic://open?url=" + quote(URL, safe="")):
            self.assertEqual(parse_farm_target({"TaskType": FARM_TASK_TYPE,
                                               "BtnJumpURL": url}), 42)
        for url in (URL + "&starId=43", URL.replace("starId=42", "starId=-1"),
                    URL.replace("game.y.qq.com", "game.y.qq.com.evil.test"),
                    URL.replace("game.y.qq.com", "user:secret@game.y.qq.com"),
                    URL.replace("index.html", "other.html"), URL + "\n"):
            with self.subTest(url=url), self.assertRaises(FarmError):
                parse_farm_target({"TaskType": FARM_TASK_TYPE, "BtnJumpURL": url})

    def test_normal_seed_really_grows_and_harvests_once(self):
        farm = FakeFarm()
        result = farm.run()
        self.assertEqual((result["planted"], result["harvested"]), (1, 1))
        self.assertGreaterEqual(farm.now, 1060)
        self.assertTrue(all(0 < seconds <= 30 for seconds in farm.sleeps))
        self.assertEqual([c[0] for c in farm.writes()], ["Plant", "Harvest"])
        self.assertEqual(farm.writes()[1][1], {"seq": 7, "pId": 212, "guideId": 0,
                                              "tid": "server-provided-id", "ver": 1})
        self.assertNotIn("done", result)

    def test_other_singer_never_switches_or_writes(self):
        farm = FakeFarm()
        farm.singer = 43
        with self.assertRaises(FarmError):
            farm.run()
        self.assertEqual(farm.writes(), [])
        self.assertEqual([c[0] for c in farm.calls], ["GetCurrentSinger"])

    def test_paid_ads_missing_or_slow_config_never_writes(self):
        for key, value in (("lvCoinPrice", "1"), ("adPack", [1]), ("kbPack", [1]),
                           ("adPackNum", 1), ("baseT", "3600"), ("scene", None)):
            with self.subTest(key=key):
                farm = FakeFarm()
                farm.config["plants"]["plants"][0][key] = value
                with self.assertRaises(FarmError):
                    farm.run()
                self.assertEqual(farm.writes(), [])
        for section in (None, [], "invalid", {"plants": None}):
            farm = FakeFarm()
            farm.config = {"plants": section}
            with self.subTest(section=section), self.assertRaises(FarmError):
                farm.run()
            self.assertEqual(farm.writes(), [])

    def test_finished_task_never_establishes_session_or_reads_account(self):
        farm = FakeFarm()
        self.assertFalse(farm.run(need=0)["changed"])
        self.assertEqual(farm.calls, [])
        with patch("modules.qq_tasks.farm_actions.FarmClient") as client_class:
            result = perform_free_farm(object(), {"TaskType": FARM_TASK_TYPE,
                    "BtnJumpURL": URL, "TotalTimes": 3, "AchievedTimes": 3})
        client_class.assert_not_called()
        self.assertFalse(result["changed"])

    def test_missing_seed_or_locked_land_never_buys(self):
        for mode in ("seed", "locked", "not_unlocked"):
            farm = FakeFarm()
            if mode == "seed":
                farm.seeds = []
            elif mode == "locked":
                farm.land["lock"] = True
            else:
                farm.land["isUk"] = False
            self.assertEqual(farm.run()["harvested"], 0)
            self.assertEqual(farm.writes(), [])

    def test_daily_free_seed_is_claimed_once_then_actually_grown_and_harvested(self):
        farm = FakeFarm()
        farm.seeds = []
        farm.shop["seeds"] = [free_flower_item()]
        result = farm.run()
        self.assertEqual((result["claimed"], result["planted"], result["harvested"]), (1, 1, 1))
        self.assertEqual([c[0] for c in farm.writes()], ["FreeBuy", "Plant", "Harvest"])
        self.assertEqual(farm.writes()[0][1], {"tid": "server-provided-id", "shopT": 18,
                                              "gId": 99992, "round": "700101"})
        methods = [method for method, _ in farm.calls]
        self.assertEqual(methods.count("ShopList"), 1)
        self.assertEqual(methods[methods.index("FreeBuy") + 1], "SeedList")

    def test_no_growth_reports_specific_reason_without_guessing_stock(self):
        for mode, expected in (("locked", "没有可用空地"), ("empty", "商店未返回种子"),
                               ("advert", "未确认可领的免费库存"), ("claimed", "今日免费种子已领完")):
            with self.subTest(mode=mode):
                farm = FakeFarm()
                farm.seeds = []
                if mode == "locked":
                    farm.land["lock"] = True
                elif mode == "advert":
                    farm.shop["seeds"] = [dict(free_flower_item(), buyType=2)]
                elif mode == "claimed":
                    farm.shop["seeds"] = [dict(free_flower_item(), alBuyNum=1, lNum=0)]
                result = farm.run()
                self.assertIn(expected, result["stop_reason"])
                self.assertIn(expected, result["msg"])
                self.assertNotIn("等待勋章进度核对", result["msg"])
                self.assertEqual(farm.writes(), [])
                self.assertEqual([m for m, _ in farm.calls].count("ShopList"), int(mode != "locked"))

    def test_existing_seed_then_free_seed_both_harvest_before_stopping(self):
        farm = FakeFarm()
        farm.shop["seeds"] = [free_flower_item()]
        result = farm.run()
        self.assertEqual((result["planted"], result["claimed"], result["harvested"]), (2, 1, 2))
        self.assertEqual([m for m, _ in farm.writes()], ["Plant", "Harvest", "FreeBuy", "Plant", "Harvest"])
        self.assertIn("暂无更多", result["stop_reason"])

    def test_ads_paid_or_unverified_free_stock_never_claims(self):
        variants = (("buyType", 2), ("buyType", 3), ("goodType", 2), ("oriId", 213),
                    ("isKb", True), ("isKb", None), ("packId", "4"), ("adId", 1),
                    ("adWatchCount", 1), ("lNum", 0), ("num", 2), ("dNum", 2),
                    ("alBuyNum", 1))
        for key, value in variants:
            with self.subTest(key=key, value=value):
                farm = FakeFarm()
                farm.seeds = []
                item = free_flower_item()
                item[key] = value
                farm.shop["seeds"] = [item]
                self.assertEqual(farm.run()["claimed"], 0)
                self.assertEqual(farm.writes(), [])

    def test_stale_free_stock_or_unknown_claim_stops_without_retry(self):
        for mode in ("stale", "unknown", "pending"):
            with self.subTest(mode=mode):
                farm = FakeFarm()
                farm.seeds = []
                farm.shop["seeds"] = [free_flower_item()]
                if mode == "stale":
                    farm.shop["round"] = "700102"
                elif mode == "unknown":
                    farm.fail_on = "FreeBuy"
                else:
                    farm.confirm_claim = False
                with self.assertRaises(FarmError) as caught:
                    farm.run()
                self.assertEqual(caught.exception.changed, mode != "stale")
                self.assertEqual([c[0] for c in farm.writes()], [] if mode == "stale" else ["FreeBuy"])

    def test_unknown_plant_response_or_unchanged_land_is_not_retried(self):
        for unknown in (True, False):
            farm = FakeFarm()
            if unknown:
                farm.fail_on = "Plant"
            else:
                farm.confirm_plant = False
            with self.assertRaises(FarmError) as caught:
                farm.run()
            self.assertTrue(caught.exception.changed)
            self.assertEqual([c[0] for c in farm.writes()], ["Plant"])

    def test_harvest_verification_or_pending_is_not_retried(self):
        for mode in ("verify", "pending", "unknown"):
            farm = FakeFarm()
            if mode == "verify":
                farm.harvest_code = 4606
            elif mode == "pending":
                farm.confirm_harvest = False
            else:
                farm.fail_on = "Harvest"
            with self.assertRaises(FarmError) as caught:
                farm.run()
            self.assertTrue(caught.exception.changed)
            self.assertEqual([c[0] for c in farm.writes()], ["Plant", "Harvest"])

    def test_only_mature_normal_flower_can_be_collected(self):
        farm = FakeFarm()
        farm.seeds = []
        farm.land.update(pId=212, begT="900", endT="960")
        result = farm.run()
        self.assertEqual((result["planted"], result["harvested"]), (0, 1))
        self.assertEqual([c[0] for c in farm.writes()], ["Harvest"])
        farm = FakeFarm()
        farm.seeds = []
        farm.land.update(pId=212, begT="900", endT="960", lock=True)
        self.assertEqual(farm.run()["harvested"], 0)
        self.assertEqual(farm.writes(), [])

    def test_signature_matches_official_canonical_order(self):
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "X-GOpen-Ts": "123", "X-GOpen-Id": "test-id",
                   "X-GOpen-App-Id": "30000048", "X-GOpen-Session-Key": "c2VjcmV0"}
        canonical = ('POST\napplication/json\napplication/json\n{}\n'
                     'x-gopen-app-id:30000048\nx-gopen-id:test-id\n'
                     'x-gopen-session-key:c2VjcmV0\nx-gopen-ts:123\n/game_smanor.Api/Lands?t=123')
        expected = hmac.new(b"secret", canonical.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(_signature("https://apigame.y.qq.com/game_smanor.Api/Lands?t=123",
                                    "{}", headers, "c2VjcmV0"), expected)

    def test_request_exception_never_exposes_credentials(self):
        client = object.__new__(FarmClient)
        client.cookie, client.user_agent = "private-cookie", "test"
        with patch("urllib.request.OpenerDirector.open", side_effect=RuntimeError("private-cookie")):
            with self.assertRaises(FarmError) as caught:
                client._post("https://apigame.y.qq.com/test", {})
        self.assertNotIn("private-cookie", str(caught.exception))
        self.assertEqual(caught.exception.error_source, "transport")

    def test_http_failure_retains_only_safe_status_code(self):
        client = object.__new__(FarmClient)
        client.cookie, client.user_agent = "private-cookie", "test"
        error = urllib.error.HTTPError("https://apigame.y.qq.com/private", 403,
                                       "private-cookie", None, None)
        with patch("urllib.request.OpenerDirector.open", side_effect=error):
            with self.assertRaises(FarmError) as caught:
                client._post("https://apigame.y.qq.com/test", {})
        self.assertEqual((caught.exception.error_source, caught.exception.error_code), ("http", 403))
        self.assertNotIn("private-cookie", str(caught.exception))
        self.assertNotIn("/private", str(caught.exception))

    def test_plain_api_errors_and_verification_stop_without_echoing_server_text(self):
        client = object.__new__(FarmClient)
        client.cookie, client.user_agent = "private-cookie", "test"
        for result in ({"error_code": 1}, {"code": 1}, {"errCode": 1},
                       {"errCode": 4606}, {"errCode": 0, "verifyUrl": "private-cookie"}):
            result["error_msg"] = "private-cookie"
            response = io.StringIO(json.dumps(result))
            with self.subTest(result=result), patch("urllib.request.OpenerDirector.open", return_value=response):
                with self.assertRaises(FarmError) as caught:
                    client._post("https://apigame.y.qq.com/test", {})
            self.assertNotIn("private-cookie", str(caught.exception))
            self.assertIn(caught.exception.error_source, ("api", "verification"))
            self.assertIn(caught.exception.error_code, (1, 4606))

    def test_authenticated_redirects_never_forward_cookie_or_session_headers(self):
        class Transport(urllib.request.BaseHandler):
            handler_order = 100

            def __init__(self, code, destination):
                self.code, self.destination, self.requests = code, destination, []

            def https_open(self, request):
                self.requests.append(request)
                if len(self.requests) != 1:
                    raise AssertionError("Authenticated redirect must not be followed")
                headers = Message(); headers["Location"] = self.destination
                response = addinfourl(io.BytesIO(b"redirect"), headers, request.full_url, self.code)
                response.msg = "Redirect"
                return response

            http_open = https_open

        client = object.__new__(FarmClient)
        client.cookie, client.user_agent = "private-cookie", "test"
        build_opener = urllib.request.build_opener
        for code in (301, 302, 303, 307, 308):
            for destination in ("https://evil.example/steal", "http://apigame.y.qq.com/insecure",
                                "https://apigame.y.qq.com/another-method"):
                transport = Transport(code, destination)
                with self.subTest(code=code, destination=destination), patch(
                        "urllib.request.build_opener",
                        side_effect=lambda *handlers: build_opener(*handlers, transport)):
                    with self.assertRaises(FarmError) as caught:
                        client._post("https://apigame.y.qq.com/game_smanor.Api/Plant", {},
                                     {"X-GOpen-Session-Key": "private-session"})
                self.assertEqual(len(transport.requests), 1)
                self.assertEqual(transport.requests[0].get_header("Cookie"), "private-cookie")
                self.assertEqual(transport.requests[0].get_header("X-gopen-session-key"), "private-session")
                self.assertNotIn("private-cookie", str(caught.exception))
                self.assertNotIn("private-session", str(caught.exception))
                self.assertNotIn(destination, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
