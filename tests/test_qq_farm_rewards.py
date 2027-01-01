"""免费通行证离线协议测试，不读取账号且不连接网络。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks.farm_actions import FarmError
from modules.qq_tasks.farm_rewards import claim_free_season_pass, SeasonPassError


def reward(amount=2, *, kind=104, item=1018):
    return {"itemType": kind, "itemId": item, "itemNum": str(amount),
            "Bid": 0, "cts": [], "score": ""}


def level(index=1, *, progress=0, required=0, claimed=False):
    return {"progressId": index, "progress": progress, "progressConf": required,
            "rewardState": claimed, "payRewardState": False,
            "rewards": [reward()], "payRewards": [reward(4)]}


class FakeFarm:
    def __init__(self):
        self.now = 1000
        self.singer = 42
        self.activity = {"tn": "1000", "pls": [
            {"aid": 1, "seasonId": 7, "begT": "900", "endT": "2000"}]}
        self.fly = {"aid": 1, "seasonId": 7, "warOrderIsOpen": True}
        self.info = {"st": "1000", "endTs": "2000", "payState": False,
                     "orderList": [level(), level(2, required=120)]}
        self.props = {"items": [{"id": 19, "num": "1", "lock": False,
                                  "boxContent": []}]}
        self.response = {"rewards": [reward()]}
        self.seeds = []
        self.calls = []
        self.submitted = False
        self.apply_claim = True
        self.claim_exception = None
        self.after_overrides = {}
        self.after_failures = {}

    def request(self, path, data):
        method = path.rsplit("/", 1)[-1]
        self.calls.append((method, deepcopy(data)))
        if self.submitted and method in self.after_failures:
            raise self.after_failures[method]
        if self.submitted and method in self.after_overrides:
            return deepcopy(self.after_overrides[method])
        if method == "GetCurrentSinger":
            return {"singerId": self.singer}
        if method == "Activity":
            return deepcopy(self.activity)
        if method == "FlyFlowerInfo":
            return deepcopy(self.fly)
        if method == "SeasonPassInfo":
            return deepcopy(self.info)
        if method == "PropList":
            return deepcopy(self.props)
        if method == "SeedList":
            return {"seeds": deepcopy(self.seeds)}
        if method == "SeasonPassRewards":
            self.submitted = True
            if self.apply_claim:
                amount = 0
                for row in self.info["orderList"]:
                    if row["progress"] >= row["progressConf"] and not row["rewardState"]:
                        amount += sum(int(r["itemNum"]) for r in row["rewards"])
                        row["rewardState"] = True
                item = next((p for p in self.props["items"] if p["id"] == 1018), None)
                if item is None:
                    self.props["items"].append({"id": 1018, "num": str(amount),
                                                "lock": False, "boxContent": []})
                else:
                    item["num"] = str(int(item["num"]) + amount)
            if self.claim_exception is not None:
                raise self.claim_exception
            return deepcopy(self.response)
        raise AssertionError(method)

    def run(self):
        return claim_free_season_pass(self, 42, clock=lambda: self.now)

    def writes(self):
        return [call for call in self.calls if call[0] == "SeasonPassRewards"]


class SeasonPassTests(unittest.TestCase):
    def test_direct_seed_tier_only_with_matching_seed_inventory(self):
        for mode in ("verified", "stock_missing", "response_wrong", "missing_before"):
            with self.subTest(mode=mode):
                farm = FakeFarm()
                seeds = [reward(1, kind=100, item=274)]
                farm.info["orderList"][0]["rewards"] = seeds
                farm.response = {"rewards": seeds if mode != "response_wrong" else [reward()]}
                farm.seeds = ([{"pId": 274, "num": "2"}] if mode != "missing_before" else None)
                if mode != "stock_missing":
                    farm.after_overrides["SeedList"] = {"seeds": [{"pId": 274, "num": "2"},
                                                                {"pId": 274, "num": "1"}]}
                def run():
                    return claim_free_season_pass(farm, 42, clock=lambda: farm.now, direct_only=True)
                if mode == "verified":
                    outcome = run()
                    self.assertTrue(outcome["verified"])
                    self.assertEqual(outcome["readback"]["inventory_delta"], 1)
                    self.assertEqual(outcome["rewards"][0]["itemId"], 274)
                    self.assertEqual(run()["state"], "nothing_available")
                else:
                    with self.assertRaises(SeasonPassError) as caught:
                        run()
                    self.assertEqual(caught.exception.changed, mode != "missing_before")
                self.assertEqual(len(farm.writes()), int(mode != "missing_before"))
                self.assertNotIn("PropList", [method for method, _ in farm.calls])

    def test_new_season_direct_seed_is_claimed_with_seed_inventory(self):
        farm = FakeFarm()
        seeds = [reward(1, kind=100, item=319)]
        farm.info["orderList"][0]["rewards"] = seeds
        farm.response = {"rewards": seeds}
        farm.seeds = []
        farm.after_overrides["SeedList"] = {"seeds": [{"pId": 319, "num": "1"}]}
        outcome = claim_free_season_pass(farm, 42, clock=lambda: farm.now, direct_only=True)
        self.assertTrue(outcome["verified"])
        self.assertEqual(outcome["rewards"], [{"itemType": 100, "itemId": 319, "itemNum": 1}])
        self.assertEqual(outcome["readback"]["inventory_delta"], 1)
        self.assertNotIn("PropList", [method for method, _ in farm.calls])

    def test_auto_mode_does_not_take_bags_or_mixed_tiers(self):
        for mixed in (False, True):
            farm = FakeFarm()
            if mixed:
                farm.info["orderList"][0]["rewards"].append(reward(1, kind=100, item=274))
            result = claim_free_season_pass(farm, 42, clock=lambda: farm.now, direct_only=True)
            self.assertFalse(result["changed"])
            self.assertFalse(farm.writes())

    def test_free_claim_exact_protocol_and_independent_readback(self):
        farm = FakeFarm()
        result = farm.run()
        self.assertEqual((result["state"], result["claimed_tiers"],
                          result["changed"], result["verified"]), ("claimed", 1, True, True))
        self.assertEqual(result["rewards"], [{"itemType": 104, "itemId": 1018, "itemNum": 2}])
        self.assertTrue(result["readback"]["complete"])
        self.assertEqual(result["readback"]["inventory_delta"], 2)
        self.assertEqual(farm.calls, [("GetCurrentSinger", {}), ("Activity", {"aid": -1}),
            ("FlyFlowerInfo", {"aid": 1}), ("SeasonPassInfo", {"seasonId": 7}),
            ("PropList", {}), ("SeedList", {}), ("GetCurrentSinger", {}),
            ("SeasonPassRewards", {"seasonId": 7}), ("GetCurrentSinger", {}),
            ("FlyFlowerInfo", {"aid": 1}), ("SeasonPassInfo", {"seasonId": 7}),
            ("PropList", {}), ("SeedList", {})])

    def test_multiple_eligible_tiers_use_one_aggregate_claim(self):
        farm = FakeFarm()
        farm.info["orderList"][1]["progress"] = 120
        farm.response = {"rewards": [reward(), reward()]}
        result = farm.run()
        self.assertEqual(result["claimed_tiers"], 2)
        self.assertEqual(result["rewards"][0]["itemNum"], 4)
        self.assertEqual(len(farm.writes()), 1)

    def test_existing_inventory_is_not_counted_as_new_reward(self):
        farm = FakeFarm()
        farm.props["items"].append({"id": 1018, "num": "5", "lock": False, "boxContent": []})
        result = farm.run()
        self.assertEqual((result["readback"]["inventory_before"],
                          result["readback"]["inventory_after"]), (5, 7))

    def test_repeat_after_confirmed_claim_is_read_only(self):
        farm = FakeFarm()
        farm.run()
        result = farm.run()
        self.assertEqual(result["state"], "nothing_available")
        self.assertEqual(len(farm.writes()), 1)
        self.assertFalse(result["changed"])

    def test_paid_pass_never_claims_or_opens_anything(self):
        farm = FakeFarm()
        farm.info["payState"] = True
        self.assertEqual(farm.run()["state"], "skipped")
        self.assertFalse(farm.writes())

    def test_no_activity_and_closed_pass_skip(self):
        for mode in ("absent", "future", "ended", "closed"):
            farm = FakeFarm()
            if mode == "absent": farm.activity["pls"] = []
            elif mode == "future": farm.activity["pls"][0]["begT"] = "1100"
            elif mode == "ended": farm.activity["pls"][0]["endT"] = "1000"
            else: farm.fly["warOrderIsOpen"] = False
            with self.subTest(mode=mode):
                self.assertEqual(farm.run()["state"], "skipped")
                self.assertFalse(farm.writes())

    def test_mismatched_singer_stops_before_activity(self):
        farm = FakeFarm()
        farm.singer = 43
        with self.assertRaises(SeasonPassError) as caught: farm.run()
        self.assertFalse(caught.exception.changed)
        self.assertEqual(farm.calls, [("GetCurrentSinger", {})])

    def test_activity_time_season_and_duplicates_fail_before_write(self):
        for mode in ("stale", "duplicate", "season", "aid", "flag", "end"):
            farm = FakeFarm()
            if mode == "stale": farm.activity["tn"] = "1"
            elif mode == "duplicate": farm.activity["pls"].append(deepcopy(farm.activity["pls"][0]))
            elif mode == "season": farm.fly["seasonId"] = 8
            elif mode == "aid": farm.fly["aid"] = 2
            elif mode == "flag": farm.fly["warOrderIsOpen"] = 1
            else: farm.info["endTs"] = "2001"
            with self.subTest(mode=mode), self.assertRaises(SeasonPassError): farm.run()
            self.assertFalse(farm.writes())

    def test_entire_preview_required_even_for_locked_tiers(self):
        for field, value in (("rewards", None), ("payRewards", None),
                             ("progress", True), ("progressConf", -1),
                             ("rewardState", 0), ("payRewardState", None)):
            farm = FakeFarm()
            farm.info["orderList"][1][field] = value
            with self.subTest(field=field), self.assertRaises(SeasonPassError): farm.run()
            self.assertFalse(farm.writes())

    def test_duplicate_and_impossible_tier_state_fail_before_write(self):
        for mode in ("duplicate", "free_early", "paid_locked"):
            farm = FakeFarm()
            row = farm.info["orderList"][1]
            if mode == "duplicate": row["progressId"] = 1
            elif mode == "free_early": row["rewardState"] = True
            else: row["payRewardState"] = True
            with self.subTest(mode=mode), self.assertRaises(SeasonPassError): farm.run()
            self.assertFalse(farm.writes())

    def test_unknown_or_nonstandard_eligible_reward_never_claims(self):
        variants = [reward(kind=100, item=212), reward(item=1011), reward(0), reward()]
        variants[-1]["cts"] = [1]
        for row in variants:
            farm = FakeFarm()
            farm.info["orderList"][0]["rewards"] = [row]
            with self.subTest(row=row), self.assertRaises(SeasonPassError): farm.run()
            self.assertFalse(farm.writes())

    def test_unknown_future_reward_does_not_expand_claim_scope(self):
        farm = FakeFarm()
        farm.info["orderList"][1]["rewards"] = [reward(kind=100, item=212)]
        self.assertEqual(farm.run()["claimed_tiers"], 1)
        self.assertEqual(farm.response["rewards"], [reward()])

    def test_inventory_invalid_or_locked_stops_before_write(self):
        for mode in ("missing", "negative", "duplicate", "locked", "content"):
            farm = FakeFarm()
            item = {"id": 1018, "num": "1", "lock": False, "boxContent": []}
            farm.props["items"].append(item)
            if mode == "missing": farm.props = {}
            elif mode == "negative": item["num"] = "-1"
            elif mode == "duplicate": farm.props["items"].append(deepcopy(item))
            elif mode == "locked": item["lock"] = True
            else: item["boxContent"] = [1]
            with self.subTest(mode=mode), self.assertRaises(SeasonPassError): farm.run()
            self.assertFalse(farm.writes())

    def test_unknown_write_is_not_retried_but_all_readbacks_are_attempted(self):
        farm = FakeFarm()
        farm.claim_exception = FarmError("SECRET raw transport data", error_source="http", error_code=500)
        with self.assertRaises(SeasonPassError) as caught: farm.run()
        exc = caught.exception
        self.assertTrue(exc.changed)
        self.assertEqual((exc.error_source, exc.error_code), ("http", 500))
        self.assertEqual(exc.season_pass["state"], "unconfirmed")
        self.assertTrue(exc.readback["complete"])
        self.assertNotIn("SECRET", str(exc))
        self.assertNotIn("SECRET", repr(exc.readback))
        self.assertEqual(len(farm.writes()), 1)
        self.assertEqual([c[0] for c in farm.calls[-5:]], [
            "GetCurrentSinger", "FlyFlowerInfo", "SeasonPassInfo", "PropList", "SeedList"])

    def test_bad_claim_response_does_not_prevent_independent_readback(self):
        for response in (None, {}, {"rewards": []}, {"rewards": [reward(3)]},
                         {"rewards": [reward(kind=100, item=212)]}):
            farm = FakeFarm()
            farm.response = response
            with self.subTest(response=response), self.assertRaises(SeasonPassError) as caught: farm.run()
            self.assertTrue(caught.exception.changed)
            self.assertTrue(caught.exception.readback["complete"])
            self.assertEqual(len(farm.writes()), 1)

    def test_success_response_without_actual_change_is_not_success(self):
        farm = FakeFarm()
        farm.apply_claim = False
        with self.assertRaises(SeasonPassError) as caught: farm.run()
        self.assertFalse(caught.exception.readback["reward_states_confirmed"])
        self.assertEqual(caught.exception.readback["inventory_delta"], 0)
        self.assertEqual(len(farm.writes()), 1)

    def test_each_failed_readback_still_reads_remaining_endpoints(self):
        for method in ("GetCurrentSinger", "FlyFlowerInfo", "SeasonPassInfo", "PropList"):
            farm = FakeFarm()
            farm.after_failures[method] = FarmError("SECRET", error_source="api", error_code=5071)
            with self.subTest(method=method), self.assertRaises(SeasonPassError) as caught: farm.run()
            self.assertFalse(caught.exception.readback["complete"])
            self.assertEqual([c[0] for c in farm.calls[-5:]], [
                "GetCurrentSinger", "FlyFlowerInfo", "SeasonPassInfo", "PropList", "SeedList"])
            self.assertNotIn("SECRET", repr(caught.exception.readback))
            self.assertEqual(len(farm.writes()), 1)

    def test_readback_changed_progress_or_paid_flag_is_unconfirmed(self):
        for mode in ("progress", "reward_preview", "pay", "extra_tier", "unrelated_claim"):
            farm = FakeFarm()
            after = deepcopy(farm.info)
            after["orderList"][0]["rewardState"] = True
            if mode == "progress": after["orderList"][1]["progress"] = 1
            elif mode == "reward_preview": after["orderList"][0]["rewards"] = [reward(3)]
            elif mode == "pay": after["payState"] = True
            elif mode == "extra_tier": after["orderList"].append(level(3, required=240))
            else:
                after["orderList"][1].update(progress=120, rewardState=True)
            farm.after_overrides["SeasonPassInfo"] = after
            with self.subTest(mode=mode), self.assertRaises(SeasonPassError) as caught: farm.run()
            self.assertFalse(caught.exception.readback["complete"])
            self.assertEqual(len(farm.writes()), 1)

    def test_inventory_delta_must_match_exactly(self):
        for amount in (0, 1, 3):
            farm = FakeFarm()
            farm.after_overrides["PropList"] = {"items": [
                {"id": 1018, "num": str(amount), "lock": False, "boxContent": []}]}
            with self.subTest(amount=amount), self.assertRaises(SeasonPassError) as caught: farm.run()
            self.assertFalse(caught.exception.readback["inventory_confirmed"])
            self.assertEqual(len(farm.writes()), 1)

    def test_error_summary_never_copies_unknown_source_or_raw_code(self):
        farm = FakeFarm()
        farm.claim_exception = FarmError("SECRET", error_source="SECRET", error_code="SECRET")
        with self.assertRaises(SeasonPassError) as caught: farm.run()
        self.assertEqual(caught.exception.readback["errors"], [{"stage": "claim"}])
        self.assertIsNone(caught.exception.error_source)
        self.assertIsNone(caught.exception.error_code)

    def test_expanded_seed_diagnostic_does_not_relax_claim_success_gate(self):
        farm = FakeFarm()
        farm.response = {"rewards": [reward(kind=100, item=224)]}
        farm.after_overrides["PropList"] = {"items": []}
        farm.after_overrides["SeedList"] = {"seeds": [
            {"pId": 224, "num": "2", "bId": "SECRET", "cts": ["SECRET"], "score": "SECRET"}]}
        with self.assertRaises(SeasonPassError) as caught: farm.run()
        readback = caught.exception.readback
        self.assertTrue(caught.exception.changed)
        self.assertFalse(readback["complete"])
        self.assertEqual(readback["seed_readback"]["changes"], [
            {"pId": 224, "before": 0, "after": 2, "delta": 2}])
        self.assertEqual(readback["response_shape"]["reward_items"][0]["itemType"], 100)
        self.assertNotIn("SECRET", repr(readback))
        self.assertEqual(len(farm.writes()), 1)

    def test_response_shape_does_not_copy_unrecognized_fields_or_messages(self):
        farm = FakeFarm()
        farm.response.update({"SECRET_ACCOUNT_KEY": "SECRET", "message": "SECRET"})
        farm.response["rewards"][0]["SECRET_PROOF"] = "SECRET"
        result = farm.run()
        shape = result["readback"]["response_shape"]
        self.assertEqual(shape["other_field_count"], 1)
        self.assertIn("message", shape["fields"])
        self.assertNotIn("SECRET", repr(shape))

    def test_seed_diagnostic_failure_does_not_change_original_success_gate(self):
        for mode in ("before", "after"):
            farm = FakeFarm()
            if mode == "after":
                farm.after_failures["SeedList"] = FarmError("SECRET", error_source="http", error_code=500)
            else:
                farm.seeds = [{"pId": 224, "num": "invalid"}]
                farm.after_overrides["SeedList"] = {"seeds": []}
            with self.subTest(mode=mode):
                result = farm.run()
                self.assertTrue(result["verified"])
                self.assertTrue(result["readback"]["complete"])
                self.assertFalse(result["readback"]["seed_readback"]["verified"])
                self.assertNotIn("SECRET", repr(result))


if __name__ == "__main__":
    unittest.main()
