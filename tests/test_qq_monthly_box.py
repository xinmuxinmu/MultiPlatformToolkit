"""只领取当月普通档已解锁的乐迷值，测试不使用账号。"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch

from modules.qq_tasks import core, monthly_box as box


NOW = 1798519849
JAN = int(datetime(2027, 1, 1, 12, tzinfo=timezone(timedelta(hours=8))).timestamp())
MID = "3100"
KEY = MID + "-2026-12@2-77"


def fixture():
    normal = {"CategID": "fan_value", "ID": KEY, "Name": "乐迷值", "Num": 50, "Status": 1, "Sp": 0}
    return {"BoxID": MID + "-2026-12", "EndTs": "1798732799", "CurBoxExp": 112,
            "BoxStatus": 1, "RelatedMedal": {"MedalID": MID, "State": 2},
            "LevelItems": [{"Level": 2, "MinBoxExp": 100, "NormalRewards": [normal],
                            "SuperRewards": [dict(normal, ID=KEY + "1")]},
                           {"Level": 3, "MinBoxExp": 200,
                            "NormalRewards": [dict(normal, ID=MID + "-2026-12@3-77", Status=0)],
                            "SuperRewards": []}]}


def award(data):
    return data["LevelItems"][0]["NormalRewards"][0]


class MonthlyRewardsTests(unittest.TestCase):
    def test_normal_only_claim_once_then_check_next_threshold(self):
        data = fixture()
        after = deepcopy(data)
        award(after)["Status"] = 2
        music = Mock()
        music._medal_call.side_effect = [(0, data), (0, {"MapResult": {KEY: 0}}), (0, after), (0, after)]
        result = box.claim_available(music, MID, clock=lambda: NOW)
        self.assertTrue(result["verified"])
        self.assertEqual((result["count"], result["amount"]), (1, 50))
        self.assertNotIn(KEY, str(result))
        self.assertEqual(box.claim_available(music, MID, clock=lambda: NOW)["next"], 200)
        self.assertEqual([c.args[1] for c in music._medal_call.call_args_list],
                         ["GetBoxHomePage", "ClaimBoxRewards", "GetBoxHomePage", "GetBoxHomePage"])
        self.assertEqual(music._medal_call.call_args_list[1].args[2], {"RewardIDs": [KEY]})

    def test_unpadded_month_box_id_and_reward_ids_are_accepted(self):
        data = fixture()
        data["BoxID"] = MID + "-2027-1"
        data["EndTs"] = "1801411199"
        key = MID + "-2027-1@2-77"
        data["LevelItems"][0]["NormalRewards"][0]["ID"] = key
        data["LevelItems"][0]["SuperRewards"][0]["ID"] = key + "1"
        data["LevelItems"][1]["NormalRewards"][0]["ID"] = MID + "-2027-1@3-77"
        after = deepcopy(data)
        after["LevelItems"][0]["NormalRewards"][0]["Status"] = 2
        music = Mock()
        music._medal_call.side_effect = [(0, data), (0, {"MapResult": {key: 0}}), (0, after), (0, after)]
        result = box.claim_available(music, MID, clock=lambda: JAN)
        self.assertTrue(result["verified"])
        self.assertEqual((result["count"], result["amount"]), (1, 50))
        self.assertEqual(music._medal_call.call_args_list[1].args[2], {"RewardIDs": [key]})

    def test_wrong_month_box_id_is_still_rejected(self):
        data = fixture()
        data["BoxID"] = MID + "-2027-1"
        data["EndTs"] = "1801411199"
        client = Mock()
        client._medal_call.return_value = (0, data)
        self.assertEqual(box.claim_available(client, MID, clock=lambda: NOW)["state"], "error")
        self.assertEqual(client._medal_call.call_count, 1)

    def test_ambiguous_eligibility_or_other_singer_never_writes(self):
        for attr, val in (("BoxID", "3100-2026-11"), ("EndTs", "1790000000"), ("BoxStatus", True),
                          ("RelatedMedal", {"MedalID": 9999, "State": 2}), ("CurBoxExp", 70),
                          ("Num", -2), ("Status", 0), ("Status", 2), ("Status", True),
                          ("ID", KEY + "1"), ("ID", "123"), ("Sp", 1), ("CategID", "paid")):
            with self.subTest(field=attr, value=val):
                data = fixture()
                (data if attr in data else award(data))[attr] = val
                client = Mock()
                client._medal_call.return_value = (0, data)
                result = box.claim_available(client, MID, clock=lambda: NOW)
                self.assertNotEqual(result["state"], "claimed")
                self.assertEqual(client._medal_call.call_count, 1)

    def test_uncertain_response_does_not_repeat_and_cannot_succeed_by_code_alone(self):
        for result in (core.QQError("private"), (0, {}), (0, {"MapResult": {KEY: False}}),
                       (0, {"MapResult": {KEY: 0}})):
            client = Mock()
            client._medal_call.side_effect = [(0, fixture()), result, (0, fixture())]
            outcome = box.claim_available(client, MID, clock=lambda: NOW)
            self.assertEqual(outcome["state"], "unconfirmed")
            self.assertNotIn("private", str(outcome))
            self.assertEqual([c.args[1] for c in client._medal_call.call_args_list],
                             ["GetBoxHomePage", "ClaimBoxRewards", "GetBoxHomePage"])

    def test_only_auto_all_free_routes_selected_medal_to_monthly_rewards(self):
        for enabled in (True, False):
            client = Mock()
            client.medals.return_value = [{"id": MID}, {"id": "other"}]
            client.medal_status.return_value = {"signed": True}
            client.task_list.return_value = [{"TaskID": "one", "TaskType": "sign_in", "Status": 2}]
            client.extra_tasks.return_value = []
            job = core.Task()
            with (patch.object(core, "MusicClient", return_value=client),
                  patch.object(core, "load_state", return_value={}),
                  patch.object(box, "claim_available", return_value={"state": "claimed", "verified": True,
                                                                     "msg": "领取普通奖励"}) as claim):
                result = job._run_medals("offline", medal_ids=[MID], monthly_rewards=enabled)
            self.assertEqual(claim.call_count, int(enabled))
            if enabled:
                claim.assert_called_once_with(client, MID)
            self.assertEqual(result["done"], int(enabled))
            self.assertEqual(result["medals"][0]["task_auto"], 0)
