"""Offline HTTP miner tests. No browser, account writes or external network."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from modules.qq_tasks import miner_http as miner, core


def page(energy=1):
    return {"Stamina": {"CurrentStamina": energy}, "RoleList": [{"RoleID": ""}],
            "RuleInfo": {"RuleDesc": "每局游戏消耗1体力值；体力耗尽时，看广告+1体力值"}}


def level(kind=1, score=100, duration=2):
    return {"LevelInfo": {"LevelNo": 1, "DurationSeconds": duration, "TargetScore": 1,
            "CurrentScore": 0, "PropList": [{"PropType": kind, "Score": score,
            "HookRecoverSpeed": 600, "Extra": {"CorrectCover": {"AlbumID": 123}}}]}}


def trace(start=1900000000000):
    return {"settlement": {"LevelNo": 1, "ActionTimeline": [
        {"ActionAt": start+900, "ActionType": 1, "Extra": {"CatchPropAction":
            {"PropType": 1, "Extra": {"CorrectCover": {"AlbumID": 123}}}}}],
        "SettleAttempt": 0, "LevelStartAt": start, "LevelEndAt": start+900},
        "score": 100, "caught": 1, "all_caught": True, "elapsed_ms": 900, "shots": 1, "misses": 0}


class RulesTests(unittest.TestCase):
    def test_only_numeric_rules_and_server_cover_identity_cross_process(self):
        response = level()
        response["cookie"] = "private"
        response["LevelInfo"]["OrderID"] = "private"
        response["LevelInfo"]["PropList"][0]["Extra"]["CardCover"] = {"Encrypted": True, "ThumbnailImgLink": "private"}
        result = miner._level(response)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["PropList"][0]["Extra"], {"CorrectCover": {"AlbumID": 123}})

    def test_proto_zero_and_enum_defaults_and_cumulative_next_score(self):
        response = level("CatchPropTypeBeat", 500)
        prop = response["LevelInfo"]["PropList"][0]
        prop.pop("Extra")
        prop.pop("HookRecoverSpeed")
        response["LevelInfo"].pop("DurationSeconds")
        result = miner._level(response, previous_score=200)
        self.assertEqual((result["DurationSeconds"], result["CurrentScore"]), (45, 200))
        self.assertEqual(result["PropList"], [{"PropType": 4, "Score": 500, "HookRecoverSpeed": 0}])

    def test_live_december_props_accept_null_extensions(self):
        response = level(duration=23)
        response["LevelInfo"]["TargetScore"] = 300
        response["LevelInfo"]["PropList"] = [
            {"PropType": kind, "Score": score, "HookRecoverSpeed": speed, "Extra": None}
            for kind, score, speed in [(1, 100, 540)]*3+[(2, 0, 470)]*2+[(5, 50, 135)]*3+[(3, 200, 620)]]
        parsed = miner._level(response)
        self.assertEqual(len(parsed["PropList"]), 9)
        self.assertTrue(all("Extra" not in p for p in parsed["PropList"]))

    def test_invalid_and_unrepresented_props_stop(self):
        for field, value in (("PropType", True), ("PropType", {}), ("PropType", 7),
                             ("Score", float("nan")), ("HookRecoverSpeed", -1), ("Extra", [])):
            response = level()
            response["LevelInfo"]["PropList"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(miner.MinerGameError):
                miner._level(response)
        for kind, count in ((1, 25), (4, 9)):
            response = level(kind)
            response["LevelInfo"]["PropList"] *= count
            with self.assertRaises(miner.MinerGameError):
                miner._level(response)

    def test_real_trace_is_converted_without_score_submission(self):
        result = trace()
        request, score = miner._validate_trace(result, miner._level(level()), 1900000000000, 1900000001000, 1)
        self.assertEqual(score, 100)
        self.assertNotIn("Score", request)
        self.assertNotIn("OrderID", request)

    def test_early_expiry_future_actions_duplicates_and_forged_scores_stop(self):
        mutations = [lambda r: r.update(score=500), lambda r: r.update(caught=2),
            lambda r: r["settlement"].update(SettleAttempt=1),
            lambda r: r["settlement"]["ActionTimeline"][0].update(ActionAt=1900000000001),
            lambda r: r["settlement"]["ActionTimeline"][0].update(ActionAt=1900000002000),
            lambda r: r["settlement"]["ActionTimeline"].append(deepcopy(r["settlement"]["ActionTimeline"][0])),
            lambda r: r["settlement"]["ActionTimeline"][0]["Extra"]["CatchPropAction"]["Extra"].update(CorrectCover={"AlbumID": 124})]
        for mutation in mutations:
            result = trace()
            mutation(result)
            with self.subTest(result=result), self.assertRaises(miner.MinerGameError):
                miner._validate_trace(result, miner._level(level()), 1900000000000, 1900000001000, 1)
        result = trace()
        result.update(score=0, caught=0, all_caught=False)
        result["settlement"]["ActionTimeline"] = []
        with self.assertRaises(miner.MinerGameError):
            miner._validate_trace(result, miner._level(level()), 1900000000000, 1900000001000, 1)


class TransportTests(unittest.TestCase):
    def response(self, value=None):
        response = Mock(status=200, headers={})
        response.read.return_value = json.dumps(value or page()).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def test_strict_official_transport_and_default_empty_role(self):
        with patch.object(miner.urllib.request.OpenerDirector, "open", return_value=self.response()) as send:
            result = miner.MinerHTTP(SimpleNamespace(cookie="private", uin=123)).request("GetStartPage", {"ActivityID": "123-1"})
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, miner._BASE+"GetStartPage")
        self.assertEqual(request.get_header("X-auth-ticket"), "private")
        self.assertEqual(request.get_header("X-gopen-app-id"), "30000068")
        http = Mock()
        http.request.return_value = result
        self.assertEqual(miner._state(http, "123-1"), {"energy": 1, "role": ""})

    def test_http_failure_has_no_retries_or_sensitive_error(self):
        response = self.response()
        response.headers = {"grpc-status": "16"}
        with patch.object(miner.urllib.request.OpenerDirector, "open", return_value=response) as send:
            with self.assertRaises(miner.MinerGameError) as caught:
                miner.MinerHTTP(SimpleNamespace(cookie="private", uin=123)).request("StartGame", {})
        self.assertEqual(send.call_count, 1)
        self.assertTrue(caught.exception.changed)
        self.assertNotIn("private", str(caught.exception))

    def test_redirects_and_ad_callback_methods_are_never_followed(self):
        self.assertIsNone(miner._NoRedirect().redirect_request(None, None, 307, "", {}, "https://invalid/"))
        with patch.object(miner.urllib.request.OpenerDirector, "open") as send:
            with self.assertRaises(miner.MinerGameError):
                miner.MinerHTTP(SimpleNamespace(cookie="private", uin=123)).request("CheckAdvert", {})
        send.assert_not_called()

    def test_zero_stamina_is_valid_but_missing_free_rules_are_not(self):
        http = Mock()
        raw = page(0)
        raw["Stamina"].pop("CurrentStamina")
        http.request.return_value = raw
        self.assertEqual(miner._state(http, "123-1")["energy"], 0)
        raw.pop("RuleInfo")
        with self.assertRaises(miner.MinerGameError):
            miner._state(http, "123-1")


class OrderProtocolTests(unittest.TestCase):
    def test_real_action_request_and_final_reward_use_the_same_order(self):
        http, runner = Mock(), Mock()
        http.request.side_effect = [
            {"OrderID": "order-fixture"}, level(),
            {"SettleInfo": {"LevelNo": 1, "CurrentScore": 100, "IsPassed": True, "IsCleared": True}},
            {"SettleInfo": {"FinalScore": 100, "RewardInfo": {"RewardNum": 1, "RewardName": "抽卡机会"}}}]
        runner.play.return_value = trace()
        with (patch.object(miner.time, "time", side_effect=[1900000000, 1900000001]),
              patch.object(miner.time, "monotonic", side_effect=[1, 2])):
            result = miner._play_order(http, runner, "123-1", {"role": ""})
        self.assertEqual(result["earned"], 1)
        calls = http.request.call_args_list
        self.assertEqual([call.args[0] for call in calls], ["GenerateOrderID", "StartGame", "SettleLevel", "SettleGame"])
        self.assertEqual(calls[1].args[1], {"OrderID": "order-fixture", "SingerID": 0, "RoleID": "", "ActivityID": "123-1"})
        self.assertEqual(calls[2].args[1], {"OrderID": "order-fixture", **trace()["settlement"]})
        self.assertNotIn("Score", calls[2].args[1])

    def test_pass_moves_to_next_level_and_failure_finishes_without_ad(self):
        http, runner = Mock(), Mock()
        second = level()
        second["LevelInfo"].update(LevelNo=2, TargetScore=500)
        second_trace = trace(1900000002000)
        second_trace["settlement"]["LevelNo"] = 2
        second_trace["score"] = 200
        runner.play.side_effect = [trace(), second_trace]
        http.request.side_effect = [
            {"OrderID": "fixture"}, level(),
            {"SettleInfo": {"LevelNo": 1, "CurrentScore": 100, "IsPassed": True}}, second,
            {"SettleInfo": {"LevelNo": 2, "CurrentScore": 200}},
            {"SettleInfo": {"FinalScore": 200, "RewardInfo": {"RewardNum": 1, "RewardName": "抽卡次数"}}}]
        with (patch.object(miner.time, "time", side_effect=[1900000000, 1900000001, 1900000002, 1900000003]),
              patch.object(miner.time, "monotonic", side_effect=[1, 2, 3, 4])):
            result = miner._play_order(http, runner, "123-1", {"role": ""})
        self.assertEqual(result["scores"], [100, 200])
        self.assertEqual(runner.play.call_args_list[1].args[0]["CurrentScore"], 100)
        self.assertEqual(http.request.call_args_list[3].args, ("StartNextLevel", {"OrderID": "fixture", "LevelNo": 1}))
        self.assertNotIn("CheckAdvert", [call.args[0] for call in http.request.call_args_list])

    def test_server_score_mismatch_never_advances_or_repeats_settlement(self):
        http, runner = Mock(), Mock()
        http.request.side_effect = [{"OrderID": "fixture"}, level(),
                                    {"SettleInfo": {"LevelNo": 1, "CurrentScore": 500}}]
        runner.play.return_value = trace()
        with (patch.object(miner.time, "time", side_effect=[1900000000, 1900000001]),
              patch.object(miner.time, "monotonic", side_effect=[1, 2]), self.assertRaises(miner.MinerGameError)):
            miner._play_order(http, runner, "123-1", {"role": ""})
        self.assertEqual(http.request.call_count, 3)

    def _final(self, settle):
        http, runner = Mock(), Mock()
        http.request.side_effect = [{"OrderID": "fixture"}, level(),
            {"SettleInfo": {"LevelNo": 1, "CurrentScore": 100, "IsPassed": True, "IsCleared": True}},
            {"SettleInfo": settle}]
        runner.play.return_value = trace()
        with (patch.object(miner.time, "time", side_effect=[1900000000, 1900000001]),
              patch.object(miner.time, "monotonic", side_effect=[1, 2])):
            return miner._play_order(http, runner, "123-1", {"role": ""}), http

    def test_prefixed_reward_name_and_absent_final_score_are_accepted(self):
        cases = [({"FinalScore": 100, "RewardInfo": {"RewardNum": 1, "RewardName": "歌词卡抽卡机会"}}, 1),
                 ({"RewardInfo": {"RewardNum": 1, "RewardName": "抽卡机会"}}, 1),
                 ({"FinalScore": None, "RewardInfo": {"RewardNum": 1, "RewardName": "抽卡次数"}}, 1)]
        for settle, earned in cases:
            with self.subTest(settle=settle):
                result, _http = self._final(settle)
                self.assertEqual(result["earned"], earned)

    def test_failed_game_without_reward_info_is_zero_earned(self):
        http, runner = Mock(), Mock()
        http.request.side_effect = [{"OrderID": "fixture"}, level(),
            {"SettleInfo": {"LevelNo": 1, "CurrentScore": 100, "IsPassed": False, "IsCleared": False}},
            {"SettleInfo": {}}]
        runner.play.return_value = trace()
        with (patch.object(miner.time, "time", side_effect=[1900000000, 1900000001]),
              patch.object(miner.time, "monotonic", side_effect=[1, 2])):
            result = miner._play_order(http, runner, "123-1", {"role": ""})
        self.assertEqual(result["earned"], 0)

    def test_conflicting_final_score_or_unknown_reward_name_keep_diagnostics(self):
        for settle in ({"FinalScore": 999, "RewardInfo": {"RewardNum": 1, "RewardName": "抽卡机会"}},
                       {"FinalScore": 100, "RewardInfo": {"RewardNum": 1, "RewardName": "乐迷值"}}):
            with self.subTest(settle=settle), self.assertRaises(miner.MinerGameError) as error:
                self._final(settle)
            self.assertEqual(error.exception.readback["expected_score"], 100)
            self.assertIn("reward_name_ok", error.exception.readback)
class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.client = SimpleNamespace(uin=123, cookie="private")
        self.http = Mock()
        self.runner = Mock()
        self.state = patch.object(miner, "_state", side_effect=[{"energy": 1, "role": ""}, {"energy": 0, "role": ""}]).start()
        self.balance = patch.object(miner, "_balance", side_effect=[100, 103]).start()
        patch.object(miner, "_task").start()
        patch.object(miner, "MinerHTTP", return_value=self.http).start()
        self.prepare = patch.object(miner, "_prepare_runner", return_value=[]).start()
        patch.object(miner, "_Runner", return_value=self.runner).start()
        self.play = patch.object(miner, "_play_order", return_value={"settled": True, "earned": 3}).start()
        self.addCleanup(patch.stopall)

    def run_game(self):
        return miner.play_free_miner_game(self.client, "123-1", journal_dir=self.temp.name)

    def test_confirmed_reward_and_empty_stamina_recheck_without_new_writes(self):
        result = self.run_game()
        self.assertEqual((result["played"], result["earned"], result["verified"]), (1, 3, True))
        saved = json.loads(next(Path(self.temp.name).glob("*.json")).read_text(encoding="utf-8"))
        self.assertNotIn("private", json.dumps(saved))
        self.assertNotIn("OrderID", saved)
        self.assertEqual(saved["energy_after"], 0)
        self.state.side_effect = None
        self.state.return_value = {"energy": 0, "role": ""}
        self.balance.side_effect = None
        self.balance.return_value = 103
        again = self.run_game()
        self.assertEqual(again["played"], 0)
        self.assertEqual(self.play.call_count, 1)
        self.runner.close.assert_called_once()

    def test_unknown_start_is_preserved_and_never_replayed(self):
        self.play.side_effect = RuntimeError("private authenticated details")
        with self.assertRaises(miner.MinerGameError) as caught:
            self.run_game()
        self.assertTrue(caught.exception.changed)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(caught.exception.readback["balance_after"], 103)
        self.assertEqual(caught.exception.readback["energy_after"], 0)
        again = self.run_game()
        self.assertEqual(again["pending"], 1)
        self.assertEqual(self.play.call_count, 1)

    def test_balance_or_stamina_mismatch_stays_pending(self):
        self.balance.side_effect = None
        self.balance.return_value = 102
        with self.assertRaises(miner.MinerGameError) as caught:
            self.run_game()
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.readback["games_confirmed"], 0)
        self.assertEqual(self.run_game()["pending"], 1)

    def test_available_free_stamina_is_all_used_and_partial_confirmation_retained(self):
        self.state.side_effect = [{"energy": 2, "role": ""}, {"energy": 1, "role": ""},
                                  {"energy": 0, "role": ""}]
        self.balance.side_effect = [100, 103, 106]
        result = self.run_game()
        self.assertEqual((result["played"], result["earned"]), (2, 6))
        self.assertEqual(self.play.call_count, 2)

    def test_later_failure_keeps_earlier_confirmed_credit(self):
        self.state.side_effect = [{"energy": 2, "role": ""}, {"energy": 1, "role": ""},
                                  {"energy": 0, "role": ""}]
        self.balance.side_effect = [100, 103, 103]
        self.play.side_effect = [{"settled": True, "earned": 3}, miner.MinerGameError("unknown")]
        with self.assertRaises(miner.MinerGameError) as caught:
            self.run_game()
        self.assertEqual(caught.exception.readback["games_confirmed"], 1)
        self.assertEqual(caught.exception.readback["earned_confirmed"], 3)
        self.assertEqual(self.play.call_count, 2)

    def test_preflight_failure_does_not_write_start_marker(self):
        self.prepare.side_effect = miner.MinerGameError("dependency unavailable")
        with self.assertRaises(miner.MinerGameError) as caught:
            self.run_game()
        self.assertFalse(caught.exception.changed)
        self.assertEqual(list(Path(self.temp.name).glob("*.json")), [])
        self.assertEqual(list(Path(self.temp.name).glob("*.lock")), [])
        self.play.assert_not_called()

    def test_zero_stamina_does_not_prepare_runner(self):
        self.state.side_effect = None
        self.state.return_value = {"energy": 0, "role": ""}
        self.assertEqual(self.run_game()["played"], 0)
        self.prepare.assert_not_called()

    def test_existing_lock_and_old_unknown_markers_stop(self):
        marker = miner._marker_path(self.client, "123-1", self.temp.name)
        marker.with_suffix(".lock").write_text("occupied")
        self.assertEqual(self.run_game()["state"], "locked")
        marker.with_suffix(".lock").unlink()
        marker.write_text('{"state":"start_attempted"}')
        self.assertEqual(self.run_game()["pending"], 1)
        self.state.assert_not_called()

    def test_client_uses_http_adapter_and_retains_safe_error_fields(self):
        with patch.object(miner, "play_free_miner_game", side_effect=miner.MinerGameError("unknown", changed=True, readback={"balance_after": 100})):
            with self.assertRaises(core.QQError) as caught:
                core.MusicClient("uin=123; qqmusic_key=fixture").miner_challenge("123-1")
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.readback, {"balance_after": 100})


class OfficialRulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.asset = core.HOME/"miner_assets"/miner._ASSET.rsplit("/", 1)[-1]
        cls.node = shutil.which("node")
        if not cls.node or not cls.asset.is_file():
            raise unittest.SkipTest("Pinned numerical asset or Node unavailable. Tests never download it.")

    def test_pinned_rule_probe_and_corrupt_asset_rejection(self):
        command = [self.node, str(miner._RUNNER)]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run([*command, str(self.asset), "--probe"], capture_output=True, text=True,
                                encoding="utf-8", timeout=10, creationflags=flags)
        self.assertEqual(json.loads(result.stdout), {"ok": True, "score": 100, "catches": 1, "collision": True})
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder)/"fake.js"
            fake.write_text("throw new Error('never run')")
            result = subprocess.run([*command, str(fake), "--probe"], capture_output=True, text=True,
                                    encoding="utf-8", timeout=10, creationflags=flags)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error", json.loads(result.stdout))

    def test_real_wall_time_process_produces_only_possible_actions(self):
        runner = miner._Runner([self.node, str(miner._RUNNER), str(self.asset)])
        rules = miner._level(level(duration=3))
        began_ms, began = int(time.time()*1000), time.monotonic()
        try:
            result = runner.play(rules, 1)
        finally:
            runner.close()
        elapsed, end_ms = time.monotonic()-began, int(time.time()*1000)
        request, score = miner._validate_trace(result, rules, began_ms, end_ms, elapsed)
        self.assertGreater(elapsed, .78)
        self.assertIn(score, (0, 100))
        self.assertEqual(len(request["ActionTimeline"]), result["caught"])


if __name__ == "__main__":
    unittest.main()
