"""家族周荣誉值阶梯奖励：从后往前领取并回读确认。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import family_rewards as fam


def rewards(*items, chance=1):
    return {"WeekHonorValue": 5180, "CurLevel": 2, "ClaimChance": chance,
            "LevelRewards": [
                {"Level": level, "HonorNeed": need, "Status": status,
                 "RewardID": f"2026-49-{level}@f1", "Desc": f"乐迷值+{level}"}
                for level, need, status in items]}


class FakeClient:
    def __init__(self, states, claim_codes=None):
        self.states = list(states)
        self.claim_codes = list(claim_codes or [])
        self.calls = []

    def _medal_call(self, module, method, param):
        self.calls.append((method, dict(param)))
        if method == "GetFamilyDailyLevelRewards":
            return 0, self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if method == "ClaimFamilyDailyLevelRewards":
            return (self.claim_codes.pop(0) if self.claim_codes else 0), {"LeftClaimChance": 0}
        raise AssertionError(method)


class FamilyTests(unittest.TestCase):
    def setUp(self):
        patch.object(fam.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def test_claims_highest_available_level_first(self):
        before = rewards((1, 1800, 1), (2, 3800, 1), (3, 9800, 0))
        after = rewards((1, 1800, 3), (2, 3800, 2), (3, 9800, 0), chance=0)
        client = FakeClient([before, before, after, after])
        result = fam.claim_family_rewards(client, "974436", family_id="f1")
        claims = [c for c in client.calls if c[0] == "ClaimFamilyDailyLevelRewards"]
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0][1]["Level"], 2)
        self.assertEqual(claims[0][1]["RewardID"], "2026-49-2@f1")
        self.assertEqual(len(result["claimed"]), 1)

    def test_no_chance_does_not_claim(self):
        state = rewards((1, 1800, 1), chance=0)
        client = FakeClient([state])
        result = fam.claim_family_rewards(client, "974436", family_id="f1")
        self.assertEqual(result["claimed"], [])
        self.assertFalse([c for c in client.calls if c[0] == "ClaimFamilyDailyLevelRewards"])

    def test_already_claimed_same_box_stops_quietly(self):
        state = rewards((1, 1800, 1))
        client = FakeClient([state, state], claim_codes=[24093])
        result = fam.claim_family_rewards(client, "974436", family_id="f1")
        self.assertEqual(result["claimed"], [])
        self.assertEqual(len([c for c in client.calls
                              if c[0] == "ClaimFamilyDailyLevelRewards"]), 1)

    def test_unreachable_levels_are_ignored(self):
        before = rewards((1, 1800, 1), (2, 3800, 0))
        after = rewards((1, 1800, 2), (2, 3800, 0), chance=0)
        client = FakeClient([before, before, after, after])
        fam.claim_family_rewards(client, "974436", family_id="f1")
        claims = [c for c in client.calls if c[0] == "ClaimFamilyDailyLevelRewards"]
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0][1]["Level"], 1)

    def test_claim_without_server_change_stops(self):
        state = rewards((1, 1800, 1))
        client = FakeClient([state, state, state])
        with self.assertRaises(fam.FamilyError):
            fam.claim_family_rewards(client, "974436", family_id="f1")
        self.assertEqual(len([c for c in client.calls
                              if c[0] == "ClaimFamilyDailyLevelRewards"]), 1)


if __name__ == "__main__":
    unittest.main()
