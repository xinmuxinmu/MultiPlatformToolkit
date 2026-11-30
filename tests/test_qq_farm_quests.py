"""农场任务 16 离线协议测试：不读取账号、不连接网络。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks.farm_actions import FarmError
from modules.qq_tasks.farm_quests import claim_free_quest16, QuestRewardError


def reward(item=886, amount=10, *, kind=2):
    return {"itemType": kind, "itemId": item, "itemNum": str(amount),
            "Bid": 0, "cts": [], "score": ""}


def task(index=16, *, finish=1, claimed=False, over=False):
    return {"cnf": {"id": index, "questType": 2, "questParam": "1",
                    "questDesc": "种植1株雏菊", "liveness": "0",
                    "rewardArr": [reward(), reward(1014)], "platRewards": []},
            "data": {"id": index, "finishCount": finish,
                     "isReward": claimed, "roundIsOver": over},
            "firstAllNum": "100"}


class FakeFarm:
    def __init__(self):
        self.singer = 42
        self.quests = {"cateGoryType": 1, "activityType": 0, "seasonId": 0,
                       "round": "261129", "dailyQuestList": task()}
        self.assets = {"assert": [{"id": 886, "num": "20"},
                                  {"id": 892, "num": "0"},
                                  {"id": 1025, "num": "0"}]}
        self.support = {"singer": {"singerId": 42}, "supportStickNum": 21,
                        "support": {"supportValue": 10, "level": 1, "maxLevel": 20,
                                    "currentLevelValue": 0, "nextLevelValue": 100}}
        self.calls = []
        self.submitted = False
        self.apply_claim = True
        self.advance = False
        self.claim_exception = None
        self.response = None
        self.after_failures = {}
        self.after_overrides = {}
        self.singer_reads = 0
        self.second_singer = None

    def request(self, path, data):
        method = path.rsplit("/", 1)[-1]
        self.calls.append((method, deepcopy(data)))
        if self.submitted and method in self.after_failures:
            raise self.after_failures[method]
        if self.submitted and method in self.after_overrides:
            return deepcopy(self.after_overrides[method])
        if method == "GetCurrentSinger":
            self.singer_reads += 1
            return {"singerId": self.second_singer if self.singer_reads == 2
                    and self.second_singer is not None else self.singer}
        if method == "GetQuestList":
            return deepcopy(self.quests)
        if method == "RefreshItem":
            return deepcopy(self.assets)
        if method == "GetSupportHome":
            return deepcopy(self.support)
        if method == "QuestFinishReward":
            self.submitted = True
            if self.apply_claim:
                if self.advance:
                    self.quests["dailyQuestList"] = task(17, finish=0)
                else:
                    self.quests["dailyQuestList"]["data"]["isReward"] = True
                self.assets["assert"][0]["num"] = str(int(self.assets["assert"][0]["num"]) + 10)
                self.support["supportStickNum"] += 10
            if self.claim_exception is not None:
                raise self.claim_exception
            return deepcopy(self.response if self.response is not None else {
                "cateGoryType": 1, "activityType": 0, "rewardArr": [reward(), reward(1014)],
                "platRewards": [], "dailyInfo": self.quests["dailyQuestList"]})
        raise AssertionError(method)

    def run(self, singer=42):
        return claim_free_quest16(self, singer)

    def writes(self):
        return [item for item in self.calls if item[0] == "QuestFinishReward"]


class QuestRewardTests(unittest.TestCase):
    def test_exact_single_claim_and_two_independent_asset_readbacks(self):
        farm = FakeFarm()
        result = farm.run()
        self.assertEqual((result["state"], result["claimed_tasks"],
                          result["changed"], result["verified"]), ("claimed", 1, True, True))
        self.assertEqual(result["rewards"], [{"itemType": 2, "itemId": 886, "itemNum": 10},
                                             {"itemType": 2, "itemId": 1014, "itemNum": 10}])
        readback = result["readback"]
        self.assertEqual((readback["gold_before"], readback["gold_after"], readback["gold_delta"]),
                         (20, 30, 10))
        self.assertEqual((readback["support_sticks_before"], readback["support_sticks_after"],
                          readback["support_sticks_delta"]), (21, 31, 10))
        self.assertTrue(readback["complete"])
        self.assertEqual(farm.calls, [("GetCurrentSinger", {}),
            ("GetQuestList", {"cateGoryType": 1, "activityType": 0}),
            ("RefreshItem", {"type": 8}), ("GetSupportHome", {}), ("GetCurrentSinger", {}),
            ("QuestFinishReward", {"cateGoryType": 1, "activityType": 0, "seasonId": 0,
                                   "questId": 16, "currentValue": 1, "round": "261129"}),
            ("GetCurrentSinger", {}),
            ("GetQuestList", {"cateGoryType": 1, "activityType": 0}),
            ("RefreshItem", {"type": 8}), ("GetSupportHome", {})])

    def test_tutorial_may_advance_to_next_task_but_never_claim_it(self):
        farm = FakeFarm()
        farm.advance = True
        result = farm.run()
        self.assertEqual(result["readback"]["task_transition"], "advanced")
        self.assertEqual(result["readback"]["task_id_after"], 17)
        self.assertTrue(result["verified"])
        again = farm.run()
        self.assertEqual(again["state"], "outside_verified_scope")
        self.assertEqual(len(farm.writes()), 1)

    def test_already_claimed_incomplete_and_over_round_are_readonly(self):
        for mode in ("claimed", "incomplete", "over"):
            farm = FakeFarm()
            row = farm.quests["dailyQuestList"]["data"]
            if mode == "claimed": row["isReward"] = True
            elif mode == "incomplete": row["finishCount"] = 0
            else: row["roundIsOver"] = True
            with self.subTest(mode=mode):
                self.assertEqual(farm.run()["state"], "nothing_available")
                self.assertFalse(farm.writes())
                self.assertEqual(len(farm.calls), 2)

    def test_repeated_call_after_claim_has_no_second_write(self):
        farm = FakeFarm()
        farm.run()
        self.assertEqual(farm.run()["state"], "nothing_available")
        self.assertEqual(len(farm.writes()), 1)

    def test_nonzero_season_uses_fresh_binding_without_guessing(self):
        farm = FakeFarm()
        farm.quests["seasonId"] = 123
        farm.run()
        self.assertEqual(farm.writes()[0][1]["currentValue"], 1)
        self.assertEqual(farm.writes()[0][1]["seasonId"], 123)

    def test_progress_beyond_verified_one_is_not_claimed(self):
        farm = FakeFarm()
        farm.quests["dailyQuestList"]["data"]["finishCount"] = 3
        with self.assertRaises(QuestRewardError): farm.run()
        self.assertFalse(farm.writes())

    def test_singer_validation_and_change_before_write_prevent_claim(self):
        for mode in ("argument", "first", "support", "second"):
            farm = FakeFarm()
            if mode == "first": farm.singer = 43
            elif mode == "support": farm.support["singer"]["singerId"] = 43
            elif mode == "second": farm.second_singer = 43
            with self.subTest(mode=mode), self.assertRaises(QuestRewardError) as caught:
                farm.run(True if mode == "argument" else 42)
            self.assertFalse(caught.exception.changed)
            self.assertFalse(farm.writes())

    def test_malformed_season_round_or_classification_fail_closed(self):
        variants = [("seasonId", True), ("seasonId", "0"), ("seasonId", -1),
                    ("seasonId", 2**31), ("round", 261129), ("round", "１23456"),
                    ("round", "SECRET"), ("round", "1234567"),
                    ("cateGoryType", True), ("cateGoryType", 2), ("activityType", 1)]
        for field, value in variants:
            farm = FakeFarm()
            farm.quests[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(QuestRewardError): farm.run()
            self.assertFalse(farm.writes())

    def test_reward_amount_type_and_metadata_are_strict(self):
        variants = [("itemType", 104), ("itemType", "2"), ("itemId", 1018),
                    ("itemNum", "11"), ("itemNum", True), ("Bid", 1),
                    ("cts", [1]), ("score", "SECRET"), ("adToken", "SECRET")]
        for field, value in variants:
            farm = FakeFarm()
            farm.quests["dailyQuestList"]["cnf"]["rewardArr"][0][field] = value
            with self.subTest(field=field), self.assertRaises(QuestRewardError): farm.run()
            self.assertFalse(farm.writes())

    def test_duplicate_and_missing_reward_are_not_aggregated_or_assumed(self):
        for mode in ("duplicate", "empty", "missing"):
            farm = FakeFarm()
            rewards = farm.quests["dailyQuestList"]["cnf"]["rewardArr"]
            if mode == "duplicate": rewards.append(deepcopy(rewards[0]))
            elif mode == "empty": rewards.clear()
            else: rewards.pop()
            with self.subTest(mode=mode), self.assertRaises(QuestRewardError): farm.run()
            self.assertFalse(farm.writes())

    def test_task_condition_and_boolean_fields_are_strict(self):
        variants = [("cnf", "questType", 3), ("cnf", "questParam", "2"),
                    ("cnf", "liveness", "1"), ("data", "id", 17),
                    ("data", "isReward", 0), ("data", "roundIsOver", 0),
                    ("data", "finishCount", "1"), ("data", "finishCount", -1)]
        for section, field, value in variants:
            farm = FakeFarm()
            farm.quests["dailyQuestList"][section][field] = value
            with self.subTest(field=field), self.assertRaises(QuestRewardError): farm.run()
            self.assertFalse(farm.writes())

    def test_platform_rewards_or_proof_fields_block_before_write(self):
        for section, field, value in [("cnf", "platRewards", [1]),
                                      ("data", "platRewards", [1]),
                                      ("cnf", "adProof", "SECRET"),
                                      ("data", "sdkToken", "SECRET")]:
            farm = FakeFarm()
            farm.quests["dailyQuestList"][section][field] = value
            with self.subTest(field=field), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertFalse(farm.writes())
            self.assertNotIn("SECRET", str(caught.exception))

    def test_bad_gold_inventory_stops_before_write(self):
        for mode in ("missing", "duplicate", "negative", "boolean", "no_gold"):
            farm = FakeFarm()
            if mode == "missing": farm.assets = {}
            elif mode == "duplicate": farm.assets["assert"].append(deepcopy(farm.assets["assert"][0]))
            elif mode == "negative": farm.assets["assert"][0]["num"] = "-1"
            elif mode == "boolean": farm.assets["assert"][0]["id"] = True
            else: farm.assets["assert"] = farm.assets["assert"][1:]
            with self.subTest(mode=mode), self.assertRaises(QuestRewardError): farm.run()
            self.assertFalse(farm.writes())

    def test_bad_support_inventory_stops_before_write(self):
        for mode in ("missing", "string", "negative", "boolean", "state"):
            farm = FakeFarm()
            if mode == "missing": farm.support.pop("supportStickNum")
            elif mode == "string": farm.support["supportStickNum"] = "21"
            elif mode == "negative": farm.support["supportStickNum"] = -1
            elif mode == "boolean": farm.support["supportStickNum"] = True
            else: farm.support["support"]["supportValue"] = None
            with self.subTest(mode=mode), self.assertRaises(QuestRewardError): farm.run()
            self.assertFalse(farm.writes())

    def test_unknown_write_is_not_retried_and_all_reads_still_run(self):
        farm = FakeFarm()
        farm.claim_exception = FarmError("SECRET session", error_source="http", error_code=500)
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        exc = caught.exception
        self.assertTrue(exc.changed)
        self.assertEqual((exc.error_source, exc.error_code), ("http", 500))
        self.assertEqual(exc.farm_quest["state"], "unconfirmed")
        self.assertFalse(exc.readback["task_confirmed"])
        self.assertTrue(exc.readback["assets_confirmed"])
        self.assertNotIn("SECRET", str(exc))
        self.assertNotIn("SECRET", repr(exc.readback))
        self.assertEqual([name for name, _ in farm.calls[-4:]],
                         ["GetCurrentSinger", "GetQuestList", "RefreshItem", "GetSupportHome"])
        self.assertEqual(len(farm.writes()), 1)

    def test_malformed_or_unexpected_claim_response_is_unconfirmed(self):
        variants = [{}, {"rewardArr": []}, {"cateGoryType": 3},
                    {"cateGoryType": 1, "rewardArr": [reward(), reward(1014, 11)]},
                    {"cateGoryType": 1, "rewardArr": [reward(), reward(1014)],
                     "platRewards": [1], "dailyInfo": task(claimed=True)}]
        for response in variants:
            farm = FakeFarm()
            farm.response = response
            with self.subTest(response=response), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertTrue(caught.exception.changed)
            self.assertTrue(caught.exception.readback["assets_confirmed"])
            self.assertFalse(caught.exception.readback["complete"])
            self.assertEqual(len(farm.writes()), 1)

    def test_response_and_readback_task_must_agree_after_chain_advance(self):
        farm = FakeFarm()
        farm.advance = True
        farm.response = {"cateGoryType": 1, "rewardArr": [reward(), reward(1014)],
                         "platRewards": [], "dailyInfo": task(18, finish=0)}
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        self.assertFalse(caught.exception.readback["task_confirmed"])
        self.assertTrue(caught.exception.readback["assets_confirmed"])
        self.assertEqual(len(farm.writes()), 1)

    def test_success_response_without_actual_changes_is_not_success(self):
        farm = FakeFarm()
        farm.apply_claim = False
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        self.assertFalse(caught.exception.readback["task_confirmed"])
        self.assertFalse(caught.exception.readback["assets_confirmed"])
        self.assertEqual(caught.exception.readback["gold_delta"], 0)
        self.assertEqual(caught.exception.readback["support_sticks_delta"], 0)
        self.assertEqual(len(farm.writes()), 1)

    def test_each_failed_readback_does_not_block_remaining_reads(self):
        for method in ("GetCurrentSinger", "GetQuestList", "RefreshItem", "GetSupportHome"):
            farm = FakeFarm()
            farm.after_failures[method] = FarmError("SECRET", error_source="api", error_code=5071)
            with self.subTest(method=method), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertFalse(caught.exception.readback["complete"])
            self.assertNotIn("SECRET", repr(caught.exception.readback))
            self.assertEqual([name for name, _ in farm.calls[-4:]],
                             ["GetCurrentSinger", "GetQuestList", "RefreshItem", "GetSupportHome"])
            self.assertEqual(len(farm.writes()), 1)

    def test_changed_season_or_round_invalidates_readback(self):
        for field, value in (("seasonId", 1), ("round", "261130")):
            farm = FakeFarm()
            after = deepcopy(farm.quests)
            after[field] = value
            after["dailyQuestList"]["data"]["isReward"] = True
            farm.after_overrides["GetQuestList"] = after
            with self.subTest(field=field), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertFalse(caught.exception.readback["binding_confirmed"])
            self.assertTrue(caught.exception.readback["assets_confirmed"])
            self.assertEqual(len(farm.writes()), 1)

    def test_each_asset_must_increase_by_exactly_ten(self):
        for kind in ("gold", "sticks"):
            for delta in (0, 9, 11):
                farm = FakeFarm()
                if kind == "gold":
                    after = deepcopy(farm.assets)
                    after["assert"][0]["num"] = str(20 + delta)
                    farm.after_overrides["RefreshItem"] = after
                else:
                    after = deepcopy(farm.support)
                    after["supportStickNum"] += delta
                    farm.after_overrides["GetSupportHome"] = after
                with self.subTest(kind=kind, delta=delta), self.assertRaises(QuestRewardError) as caught:
                    farm.run()
                self.assertFalse(caught.exception.readback["assets_confirmed"])
                self.assertEqual(len(farm.writes()), 1)

    def test_other_currencies_and_support_value_must_not_change(self):
        for mode in ("currency", "support_value", "singer"):
            farm = FakeFarm()
            if mode == "currency":
                after = deepcopy(farm.assets)
                after["assert"][0]["num"] = "30"
                after["assert"][1]["num"] = "10"
                farm.after_overrides["RefreshItem"] = after
            else:
                after = deepcopy(farm.support)
                after["supportStickNum"] = 31
                if mode == "support_value": after["support"]["supportValue"] += 1
                else: after["singer"]["singerId"] += 1
                farm.after_overrides["GetSupportHome"] = after
            with self.subTest(mode=mode), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertFalse(caught.exception.readback["assets_confirmed"])
            self.assertEqual(len(farm.writes()), 1)

    def test_task_reward_config_cannot_change_during_same_task_claim(self):
        farm = FakeFarm()
        after = deepcopy(farm.quests)
        after["dailyQuestList"]["data"]["isReward"] = True
        after["dailyQuestList"]["cnf"]["rewardArr"][0]["itemNum"] = "11"
        farm.after_overrides["GetQuestList"] = after
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        self.assertFalse(caught.exception.readback["task_confirmed"])
        self.assertEqual(len(farm.writes()), 1)

    def test_safe_diagnostics_never_copy_unknown_keys_messages_or_binding_values(self):
        farm = FakeFarm()
        farm.response = {"cateGoryType": 1, "rewardArr": [reward(), reward(1014)],
                         "platRewards": [], "dailyInfo": task(claimed=True),
                         "message": "SECRET", "SECRET_ACCOUNT_KEY": "SECRET",
                         "round": "SECRET_ROUND", "seasonId": "SECRET_SEASON"}
        farm.response["rewardArr"][0]["SECRET_PROOF"] = "SECRET"
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        shape = caught.exception.readback["response_shape"]
        self.assertEqual(shape["other_field_count"], 1)
        self.assertEqual(shape["fields"]["message"], "str")
        self.assertEqual(shape["reward_items"][0]["fields"],
                         {"itemType": "int", "itemId": "int", "itemNum": "str",
                          "Bid": "int", "cts": "list", "score": "str"})
        self.assertNotIn("SECRET", repr(caught.exception.readback))
        self.assertNotIn("261129", repr(caught.exception.readback))
        self.assertEqual(len(farm.writes()), 1)

    def test_unknown_error_sources_and_codes_are_not_copied(self):
        farm = FakeFarm()
        farm.claim_exception = FarmError("SECRET", error_source="SECRET", error_code="SECRET")
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        self.assertEqual(caught.exception.readback["errors"][0], {"stage": "claim"})
        self.assertIsNone(caught.exception.error_source)
        self.assertIsNone(caught.exception.error_code)
        self.assertNotIn("SECRET", repr(caught.exception.readback))


if __name__ == "__main__":
    unittest.main()
