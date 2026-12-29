"""QQ 音乐一键任务中的农场签到、奖励和腾地集成。"""
from copy import deepcopy
import unittest
from unittest.mock import patch

from modules.qq_tasks import core, farm_actions as farm, farm_signin
from test_qq_farm_actions import FakeFarm, sign_in_page, URL
from test_qq_farm_plot import OccupiedFarm
from test_qq_farm_rewards import FakeFarm as FakeSeason, reward


def task(**fields):
    return {"TaskType": farm.FARM_TASK_TYPE, "TaskID": "farm", "BtnJumpURL": URL,
            "Title": "乐迷花", "Status": 0, "TotalTimes": 3, "AchievedTimes": 0, **fields}


class FarmDailyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(core.Task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}))
        self.enterContext(patch.object(core.Task, '_run_luckgod', return_value={'state': 'completed'}))
        self.enterContext(patch.object(core.Task, '_run_golden_egg', return_value={
            'state': 'already_signed', 'changed': False, 'verified': True}))

    def test_incomplete_signin_response_still_reads_status_and_stock_once(self):
        fake = FakeFarm()
        fake.sign_state, fake.sign_count = False, 0
        request, calls = fake.request, []

        def incomplete(path, data):
            calls.append(path.rsplit("/", 1)[-1])
            response = request(path, data)
            return {} if path.endswith("/SignIn") else response

        fake.request = incomplete
        with self.assertRaises(farm.FarmError) as raised:
            farm.claim_free_daily_sign_in(fake, 42, clock=lambda: fake.now)
        self.assertTrue(raised.exception.changed)
        self.assertTrue(raised.exception.farm_sign_in["readback"]["status_confirmed"])
        self.assertFalse(raised.exception.farm_sign_in["readback"]["response_confirmed"])
        self.assertEqual(calls.count("SignIn"), 1)
        self.assertEqual(calls.count("SignInPage"), 2)
        self.assertEqual(calls.count("PropList"), 2)

    def test_direct_coin_prop_and_expanded_seed_read_their_own_assets(self):
        for kind, item, quantity in [(2, 886, 6000), (101, 41, 2), (104, 1008, 1)]:
            with self.subTest(kind=kind):
                fake = FakeFarm()
                fake.sign_state, fake.sign_count = False, 0
                day = sign_in_page(fake.now, signed=False, count=0)["dayList"][0]
                day["rewardArr"] = [reward(quantity, kind=kind, item=item)]
                fake.config["plants"]["plants"].append({"pId": 901, "type": 3})
                actual = (100, 901) if kind == 104 else (kind, item)
                fake.sign_reward_override = [reward(quantity, kind=actual[0], item=actual[1])]
                request = fake.request

                def handle(path, data):
                    if path.endswith("/RefreshItem"):
                        self.assertEqual(data, {"type": 8})
                        return {"assert": [{"id": 886, "num": 14 + (6000 if fake.sign_state else 0)}]}
                    result = request(path, data)
                    if path.endswith("/SignInPage"):
                        result["dayList"] = [dict(day, isSigned=fake.sign_state)]
                    if path.endswith("/SignIn"):
                        fake.props = [{"id": 41, "num": 2, "lock": False}]
                        fake.seeds.append({"pId": 901, "num": "1"})
                    return result

                fake.request = handle
                result = farm.claim_free_daily_sign_in(fake, 42, clock=lambda: fake.now)
                self.assertEqual(result["state"], "signed")
                self.assertEqual(result["rewards"][0]["itemId"], actual[1])
                self.assertEqual(fake.writes(), [("SignIn", {})])
                self.assertEqual(farm.claim_free_daily_sign_in(fake, 42, clock=lambda: fake.now)["state"],
                                 "already_signed")
                self.assertEqual(fake.writes(), [("SignIn", {})])

    def test_unrecognized_box_or_invalid_preview_never_submits(self):
        for contents in ([reward(1, kind=104, item=999)], [reward(), reward(1, kind=2, item=886)],
                         [reward(1, kind=101, item=500)]):
            fake = FakeFarm()
            fake.sign_state, fake.sign_count = False, 0
            day = sign_in_page(fake.now, signed=False, count=0)["dayList"][0]
            fake.sign_page_override["dayList"] = [dict(day, rewardArr=contents)]
            with self.assertRaises(farm.FarmError):
                farm.claim_free_daily_sign_in(fake, 42, clock=lambda: fake.now)
            self.assertFalse(fake.writes())

    def test_ambiguous_unverified_or_unselected_farm_never_opens_session(self):
        view = core._task_view(task())
        client = object()
        for views, selected in (([], None), ([view], []), ([view], ["mini_game_singer"]),
                                ([view, view], None), ([dict(view, run_status="failed")], None),
                                ([dict(view, verified=False)], None), ([dict(view, capability="paid")], None),
                                ([dict(view, url="")], None)):
            self.assertIsNone(farm_signin.run_selected_rewards(client, views, selected, set()))

    def test_signin_unknown_stops_season_writes_and_repeated_singer(self):
        fake = FakeFarm()
        fake.sign_state, fake.sign_count = False, 0
        fake.fail_on = "SignIn"
        seen = set()
        with (patch.object(farm_signin, "FarmClient", return_value=fake),
              patch.object(farm_signin, "claim_free_season_pass") as season,
              patch.object(farm_signin.time, "time", return_value=fake.now)):
            args = (type("Offline", (), {"cookie": "private"})(), [core._task_view(task())], None, seen)
            result = farm_signin.run_selected_rewards(*args)
            self.assertEqual(result["signin"]["state"], "unconfirmed")
            self.assertEqual((result["done"], result["fail"]), (0, 1))
            self.assertIsNone(farm_signin.run_selected_rewards(*args))
            self.assertEqual(fake.writes(), [("SignIn", {})])
            season.assert_not_called()
            self.assertNotIn("private", repr(result))

    def test_actual_start_runs_only_selected_singer_and_keeps_partial_flower_separate(self):
        for enable, full in [(True, False), (False, False), (True, True)]:
            with self.subTest(enabled=enable, full=full):
                grow = OccupiedFarm()
                checkin = FakeFarm()
                checkin.sign_state, checkin.sign_count = False, 0
                season = FakeSeason()
                direct = [reward(1, kind=100, item=274)]
                season.info["orderList"][0]["rewards"] = direct
                season.response = {"rewards": direct}
                season.after_overrides["SeedList"] = {"seeds": [{"pId": 274, "num": 1}]}
                request = checkin.request

                def daily(path, data):
                    if path.rsplit("/", 1)[-1] in ("SeasonPassRewards", "SeasonPassInfo", "SeedList",
                                                   "FlyFlowerInfo", "Activity"):
                        return season.request(path, data)
                    return request(path, data)

                checkin.request = daily
                cfg = {**core.DEFAULT_MUSIC, "cookie": "uin=123; qqmusic_key=offline",
                       "medal_selected_ids": ["chosen"], "sign_enable": False, "moneytree_enable": False,
                       "card_pool_enable": False, "lottery_enable": False, "redpack_enable": False,
                       "family_enable": False, "farm_harvest_enable": enable, "farm_rewards_enable": enable}
                actual_growth = farm.run_free_farm
                actual_season = farm_signin.claim_free_season_pass

                def grow_once(instance, singer, need, **kwargs):
                    self.assertIs(instance, grow)
                    self.assertEqual(singer, 42)
                    return actual_growth(instance, singer, need, allow_harvest=kwargs["allow_harvest"],
                                         clock=lambda: grow.now, sleep=lambda s: setattr(grow, "now", grow.now + s))

                def run_season(instance, singer, **kwargs):
                    return actual_season(instance, singer, clock=lambda: season.now, **kwargs)

                def items(mid):
                    self.assertEqual(mid, "chosen")
                    return [task(AchievedTimes=3 if full else int(grow.stock == 3))]

                job = core.Task()
                with (patch.object(core.MusicClient, "medals", return_value=[{"id": "chosen"}, {"id": "other"}]),
                      patch.object(core.MusicClient, "medal_status", return_value={"signed": True}),
                      patch.object(core.MusicClient, "task_list", side_effect=items),
                      patch.object(core.MusicClient, "extra_tasks", return_value=[]),
                      patch.object(farm, "FarmClient", return_value=grow),
                      patch.object(farm, "run_free_farm", side_effect=grow_once),
                      patch.object(farm_signin, "FarmClient", return_value=checkin),
                      patch.object(farm_signin, "claim_free_season_pass", side_effect=run_season),
                      patch.object(farm_signin.time, "time", return_value=checkin.now),
                      patch.object(core, "load_state", return_value={}), patch.object(core, "save_state")):
                    job._run(deepcopy(cfg))
                self.assertNotIn("error", job.summary, job.summary)
                one, other = job.summary["medal"]["medals"]
                self.assertTrue(other["unselected"])
                self.assertEqual(one["task_done"], int(full))
                self.assertEqual(one["task_auto"], 0)
                self.assertEqual(one["tasks"][0]["finish"], 3 if full else int(enable))
                self.assertEqual(job.summary["done"], 2 if enable else 0)
                self.assertEqual(job.summary["fail"], 0)
                self.assertEqual(len(checkin.writes()), int(enable))
                self.assertEqual(len(season.writes()), int(enable))
                self.assertEqual(len(grow.writes()), 0 if full else 4 if enable else 1)
                self.assertNotIn("qqmusic_key", repr(job.summary))
