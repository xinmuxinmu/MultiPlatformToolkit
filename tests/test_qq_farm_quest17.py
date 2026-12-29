"""任务 17 和受限 16/17 聚合入口离线测试，不加载账号或联网。"""
from copy import deepcopy
import unittest

from test_qq_farm_actions import FakeFarm as FlowerFarm
from test_qq_farm_quests import FakeFarm, reward, task
from modules.qq_tasks.farm_actions import FarmError, run_free_farm
from modules.qq_tasks.farm_quests import (claim_free_quest17, claim_free_quests,
                                          QuestRewardError, _claim_free_quest)


def quest(index=17, *, finish=1):
    value = task(index, finish=finish)
    if index == 17:
        value["cnf"]["questType"] = 3
        value["cnf"]["rewardArr"] = [reward(amount=20), reward(1014)]
    return value


class FakeQuests(FakeFarm):
    def __init__(self, start=17):
        super().__init__()
        self.quests["dailyQuestList"] = quest(start)
        self.assets["assert"][0]["num"] = "30"
        self.support["supportStickNum"] = 31
        self.next_finish = {}
        self.next_kind = {}
        self.claim_errors = {}

    def request(self, path, data):
        if not path.endswith("/QuestFinishReward"):
            return super().request(path, data)
        self.calls.append(("QuestFinishReward", deepcopy(data)))
        self.submitted = True
        index = data["questId"]
        if index not in (16, 17):
            raise AssertionError("write outside 16/17")
        if self.apply_claim:
            if self.advance:
                after = index + 1
                self.quests["dailyQuestList"] = quest(after, finish=self.next_finish.get(after, 0))
                if after in self.next_kind:
                    self.quests["dailyQuestList"]["cnf"]["questType"] = self.next_kind[after]
            else:
                self.quests["dailyQuestList"]["data"]["isReward"] = True
            gain = 10 if index == 16 else 20
            self.assets["assert"][0]["num"] = str(int(self.assets["assert"][0]["num"]) + gain)
            self.support["supportStickNum"] += 10
        failure = self.claim_errors.get(index, self.claim_exception)
        if failure is not None:
            raise failure
        return deepcopy(self.response if self.response is not None else {
            "cateGoryType": 1, "activityType": 0, "platRewards": [],
            "rewardArr": [reward(amount=10 if index == 16 else 20), reward(1014)],
            "dailyInfo": self.quests["dailyQuestList"]})

    def run(self, singer=42):
        return claim_free_quest17(self, singer)


class FlowerQuestTests(unittest.TestCase):
    def grow(self, quests, *, credit=True, seed=True):
        farm = FlowerFarm()
        if not seed:
            farm.seeds = []
        plant_request = farm.request

        def request(path, data):
            method = path.rsplit("/", 1)[-1]
            if method in {"GetQuestList", "RefreshItem", "GetSupportHome", "QuestFinishReward"}:
                return quests.request(path, data)
            result = plant_request(path, data)
            if method == "Harvest" and credit:
                quests.quests["dailyQuestList"]["data"]["finishCount"] = 1
            return result

        farm.request = request
        return run_free_farm(farm, 42, 1, clock=lambda: farm.now,
                             sleep=lambda delay: setattr(farm, "now", farm.now + delay),
                             claim_quest_rewards=True)

    def test_newly_credited_harvest_claims_17_in_same_run(self):
        quests = FakeQuests()
        quests.quests["dailyQuestList"] = quest(17, finish=0)
        result = self.grow(quests)
        self.assertEqual(result["harvested"], 1)
        self.assertTrue(result["farm_quest"]["verified"])
        self.assertIn("20 金币、10 应援棒", result["msg"])
        self.assertEqual([data["questId"] for _, data in quests.writes()], [17])
        self.assertNotIn("done", result)

    def test_before_and_after_harvest_claims_preserve_both_rewards(self):
        quests = FakeQuests(start=16)
        quests.advance = True
        result = self.grow(quests)
        self.assertEqual([data["questId"] for _, data in quests.writes()], [16, 17])
        self.assertEqual(result["farm_quest"]["claimed_tasks"], 2)
        self.assertIn("30 金币、20 应援棒", result["msg"])

    def test_incomplete_16_is_checked_after_growth_without_assuming_17_credit(self):
        quests = FakeQuests(start=16)
        quests.quests["dailyQuestList"] = quest(16, finish=0)
        quests.advance = True
        result = self.grow(quests)
        self.assertEqual([data["questId"] for _, data in quests.writes()], [16])
        self.assertIn("10 金币、10 应援棒", result["msg"])
        self.assertEqual(result["farm_quest"]["claimed_tasks"], 1)

    def test_previously_claimed_quest_is_not_replayed_after_growth(self):
        quests = FakeQuests()
        result = self.grow(quests)
        self.assertEqual([data["questId"] for _, data in quests.writes()], [17])
        self.assertEqual(result["farm_quest"]["claimed_tasks"], 1)
        self.assertEqual([name for name, _ in quests.calls].count("GetQuestList"), 3)

    def test_no_server_credit_or_no_harvest_never_claims(self):
        for seed in (True, False):
            quests = FakeQuests()
            quests.quests["dailyQuestList"] = quest(17, finish=0)
            result = self.grow(quests, credit=False, seed=seed)
            self.assertFalse(quests.writes())
            self.assertEqual(result["farm_quest"]["claimed_tasks"], 0)
            self.assertEqual([name for name, _ in quests.calls].count("GetQuestList"), 2 + int(seed))

    def test_unconfirmed_post_harvest_claim_is_never_repeated(self):
        quests = FakeQuests()
        quests.quests["dailyQuestList"] = quest(17, finish=0)
        quests.claim_exception = FarmError("PRIVATE")
        with self.assertRaises(FarmError) as caught:
            self.grow(quests)
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.farm_quest["state"], "unconfirmed")
        self.assertNotIn("PRIVATE", str(caught.exception))
        self.assertEqual(len(quests.writes()), 1)


class Quest17Tests(unittest.TestCase):
    def test_single_17_write_and_exact_twenty_gold_ten_stick_readbacks(self):
        farm = FakeQuests()
        result = farm.run()
        self.assertEqual((result["state"], result["quest_id"], result["claimed_tasks"],
                          result["changed"], result["verified"]), ("claimed", 17, 1, True, True))
        self.assertEqual(result["rewards"], [
            {"itemType": 2, "itemId": 886, "itemNum": 20},
            {"itemType": 2, "itemId": 1014, "itemNum": 10}])
        self.assertEqual(farm.writes(), [("QuestFinishReward", {
            "cateGoryType": 1, "activityType": 0, "seasonId": 0, "questId": 17,
            "currentValue": 1, "round": "261129"})])
        readback = result["readback"]
        self.assertTrue(readback["complete"])
        self.assertEqual((readback["gold_before"], readback["gold_after"],
                          readback["gold_delta"]), (30, 50, 20))
        self.assertEqual((readback["support_sticks_before"], readback["support_sticks_after"],
                          readback["support_sticks_delta"]), (31, 41, 10))
        self.assertEqual([name for name, _ in farm.calls[-4:]],
                         ["GetCurrentSinger", "GetQuestList", "RefreshItem", "GetSupportHome"])

    def test_17_may_advance_to_18_without_claiming_18(self):
        farm = FakeQuests()
        farm.advance = True
        farm.next_finish[18] = 1
        result = farm.run()
        self.assertEqual(result["readback"]["task_transition"], "advanced")
        self.assertEqual(result["readback"]["task_id_after"], 18)
        self.assertEqual(farm.run()["state"], "outside_verified_scope")
        self.assertEqual(len(farm.writes()), 1)

    def test_repeat_claimed_or_incomplete_17_is_readonly(self):
        farm = FakeQuests()
        farm.quests["dailyQuestList"]["data"]["finishCount"] = 0
        self.assertEqual(farm.run()["state"], "nothing_available")
        self.assertFalse(farm.writes())
        farm.quests["dailyQuestList"]["data"]["finishCount"] = 1
        farm.run()
        self.assertEqual(farm.run()["state"], "nothing_available")
        self.assertEqual(len(farm.writes()), 1)

    def test_wrong_17_type_condition_progress_or_reward_is_not_claimed(self):
        variants = [("cnf", "questType", 2), ("cnf", "questParam", "2"),
                    ("cnf", "liveness", "1"), ("data", "finishCount", 2),
                    ("cnf", "rewardArr", [reward(), reward(1014)])]
        for section, field, value in variants:
            farm = FakeQuests()
            farm.quests["dailyQuestList"][section][field] = value
            with self.subTest(field=field), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertFalse(farm.writes())
            self.assertFalse(caught.exception.changed)
            self.assertEqual(caught.exception.farm_quest["quest_id"], 17)

    def test_17_platform_rewards_or_proof_still_block_before_write(self):
        for field, value in (("platRewards", [1]), ("sdkProof", "SECRET")):
            farm = FakeQuests()
            farm.quests["dailyQuestList"]["cnf"][field] = value
            with self.subTest(field=field), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertFalse(farm.writes())
            self.assertNotIn("SECRET", str(caught.exception))

    def test_17_gold_increment_cannot_use_old_ten_gold_rule(self):
        for gain in (10, 19, 21):
            farm = FakeQuests()
            after = deepcopy(farm.assets)
            after["assert"][0]["num"] = str(30 + gain)
            farm.after_overrides["RefreshItem"] = after
            with self.subTest(gain=gain), self.assertRaises(QuestRewardError) as caught: farm.run()
            self.assertTrue(caught.exception.changed)
            self.assertFalse(caught.exception.readback["gold_confirmed"])
            self.assertEqual(len(farm.writes()), 1)

    def test_17_response_must_match_twenty_gold_and_ten_sticks(self):
        farm = FakeQuests()
        farm.response = {"cateGoryType": 1, "rewardArr": [reward(), reward(1014)],
                         "platRewards": [], "dailyInfo": quest(17)}
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        self.assertTrue(caught.exception.readback["assets_confirmed"])
        self.assertFalse(caught.exception.readback["complete"])
        self.assertEqual(caught.exception.farm_quest["quest_id"], 17)
        self.assertEqual(len(farm.writes()), 1)

    def test_unknown_17_write_runs_all_reads_once_without_replay(self):
        farm = FakeQuests()
        farm.claim_exception = FarmError("SECRET", error_source="http", error_code=500)
        with self.assertRaises(QuestRewardError) as caught: farm.run()
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.farm_quest["quest_id"], 17)
        self.assertEqual(caught.exception.readback["gold_delta"], 20)
        self.assertNotIn("SECRET", repr(caught.exception.readback))
        self.assertEqual([name for name, _ in farm.calls[-4:]],
                         ["GetCurrentSinger", "GetQuestList", "RefreshItem", "GetSupportHome"])
        self.assertEqual(len(farm.writes()), 1)

    def test_private_shared_helper_also_rejects_scope_expansion(self):
        for index, kind, amounts in ((18, 3, ((2, 886, 20), (2, 1014, 10))),
                                     (17, 2, ((2, 886, 20), (2, 1014, 10))),
                                     (17, 3, ((2, 886, 30), (2, 1014, 10)))):
            farm = FakeQuests()
            with self.subTest(index=index, kind=kind), self.assertRaises(QuestRewardError):
                _claim_free_quest(farm, 42, index, kind, amounts)
            self.assertFalse(farm.calls)


class AggregateQuestTests(unittest.TestCase):
    def test_current_17_only_claims_17_after_readonly_16_check(self):
        farm = FakeQuests()
        result = claim_free_quests(farm, 42)
        self.assertEqual((result["state"], result["claimed_tasks"], result["changed"],
                          result["verified"]), ("claimed", 1, True, True))
        self.assertEqual(result["quest_ids"], [16, 17])
        self.assertEqual([r["state"] for r in result["quests"]],
                         ["outside_verified_scope", "claimed"])
        self.assertEqual([data["questId"] for _, data in farm.writes()], [17])
        self.assertEqual(result["rewards"][0]["itemNum"], 20)

    def test_both_verified_quests_claim_at_most_once_each_and_sum_rewards(self):
        farm = FakeQuests(start=16)
        farm.advance = True
        farm.next_finish = {17: 1, 18: 1}
        result = claim_free_quests(farm, 42)
        self.assertEqual((result["claimed_tasks"], result["changed"], result["verified"]),
                         (2, True, True))
        self.assertEqual(result["rewards"], [{"itemType": 2, "itemId": 886, "itemNum": 30},
                                             {"itemType": 2, "itemId": 1014, "itemNum": 20}])
        self.assertEqual([data["questId"] for _, data in farm.writes()], [16, 17])
        self.assertEqual(farm.quests["dailyQuestList"]["data"]["id"], 18)
        self.assertEqual(claim_free_quests(farm, 42)["claimed_tasks"], 0)
        self.assertEqual(len(farm.writes()), 2)

    def test_16_claim_does_not_create_17_progress(self):
        farm = FakeQuests(start=16)
        farm.advance = True
        result = claim_free_quests(farm, 42)
        self.assertEqual(result["claimed_tasks"], 1)
        self.assertEqual(result["rewards"][0]["itemNum"], 10)
        self.assertEqual(result["quests"][1]["state"], "nothing_available")
        self.assertEqual([data["questId"] for _, data in farm.writes()], [16])

    def test_18_is_only_read_and_never_expands_aggregate_scope(self):
        farm = FakeQuests(start=18)
        result = claim_free_quests(farm, 42)
        self.assertEqual((result["state"], result["changed"], result["claimed_tasks"],
                          result["verified"]), ("nothing_available", False, 0, True))
        self.assertEqual(result["rewards"], [])
        self.assertFalse(farm.writes())

    def test_first_precheck_error_stops_second_helper(self):
        farm = FakeQuests(start=16)
        farm.quests["dailyQuestList"]["cnf"]["questParam"] = "2"
        with self.assertRaises(QuestRewardError) as caught: claim_free_quests(farm, 42)
        self.assertFalse(caught.exception.changed)
        self.assertEqual(caught.exception.farm_quest["state"], "failed")
        self.assertEqual(caught.exception.farm_quest["quest_ids"], [16])
        self.assertEqual(len(farm.calls), 2)
        self.assertFalse(farm.writes())

    def test_unknown_first_write_never_starts_second_helper(self):
        farm = FakeQuests(start=16)
        farm.advance = True
        farm.next_finish[17] = 1
        farm.claim_errors[16] = FarmError("SECRET", error_source="transport")
        with self.assertRaises(QuestRewardError) as caught: claim_free_quests(farm, 42)
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.farm_quest["state"], "unconfirmed")
        self.assertEqual(caught.exception.farm_quest["quest_ids"], [16])
        self.assertEqual([data["questId"] for _, data in farm.writes()], [16])
        self.assertNotIn("SECRET", repr(caught.exception.farm_quest))

    def test_unknown_second_write_preserves_first_confirmed_reward(self):
        farm = FakeQuests(start=16)
        farm.advance = True
        farm.next_finish[17] = 1
        farm.claim_errors[17] = FarmError("SECRET", error_source="http", error_code=500)
        with self.assertRaises(QuestRewardError) as caught: claim_free_quests(farm, 42)
        result = caught.exception.farm_quest
        self.assertTrue(caught.exception.changed)
        self.assertEqual((result["state"], result["claimed_tasks"], result["changed"],
                          result["verified"]), ("unconfirmed", 1, True, False))
        self.assertEqual(result["rewards"][0]["itemNum"], 10)
        self.assertEqual(result["quests"][0]["state"], "claimed")
        self.assertEqual(result["quests"][1]["state"], "unconfirmed")
        self.assertEqual([data["questId"] for _, data in farm.writes()], [16, 17])
        self.assertNotIn("SECRET", repr(result))

    def test_second_precheck_error_cannot_erase_prior_confirmed_write(self):
        farm = FakeQuests(start=16)
        farm.advance = True
        farm.next_finish[17] = 1
        farm.next_kind[17] = 2
        with self.assertRaises(QuestRewardError) as caught: claim_free_quests(farm, 42)
        result = caught.exception.farm_quest
        self.assertTrue(caught.exception.changed)
        self.assertEqual((result["state"], result["claimed_tasks"], result["verified"]),
                         ("partial", 1, False))
        self.assertEqual(result["rewards"][0]["itemNum"], 10)
        self.assertEqual([data["questId"] for _, data in farm.writes()], [16])


if __name__ == "__main__":
    unittest.main()
