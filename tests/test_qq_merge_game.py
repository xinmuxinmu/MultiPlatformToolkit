"""HTTP contracts and official numerical rules, without account writes."""
from copy import deepcopy
from email.message import Message
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import urllib.request
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import merge_game as merge


def page(stamina=1):
    return {"Stamina": {"CurrentStamina": stamina, "MaxStamina": 1}, "AntiCheatRuleID": 6}


def start(created=None):
    return {"CreatedAt": int(time.time()*1000) if created is None else created,
            "LevelInfos": [{"LevelNo": 1, "TargetScore": 8, "DurationSeconds": 60,
                "MergeItemRules": [{"Level": 1, "DropPercent": 100, "MergeScore": 1},
                    {"Level": 2, "DropPercent": 0, "MergeScore": 2},
                    {"Level": 3, "DropPercent": 0, "MergeScore": 3}],
                "Award": {"AwardNum": 5, "AwardName": "offline fixture"}}],
            "GameConf": {"ReviveConf": {"MaxTimes": 1, "AddSeconds": 30, "ClearTopPercent": 25},
                         "ObjectInfo": {"Name": "fixture", "SupportColor": "#ffffff"},
                         "RewardMultiplier": 2}}


def played(rules, passed=True):
    return {"results": [{"levelNo": 1, "score": 9 if passed else 0,
        "endReason": 1 if passed else 2, "startedAt": rules["CreatedAt"],
        "endedAt": rules["CreatedAt"]+7000, "totalPausedDuration": 0}],
        "drops": 11, "merges": 7 if passed else 0, "elapsed_ms": 7000, "passed_count": int(passed)}


class TargetTests(unittest.TestCase):
    def test_official_entry_id_is_distinct_from_medal_id(self):
        self.assertEqual(merge.parse_merge_target(merge._ENTRY + "?_hidehd=2&_miniplayer=1&id=974419"), "974419")

    def test_reject_ambiguous_external_or_preview_target(self):
        for url in (merge._ENTRY+"?id=0", merge._ENTRY+"?id=1&id=2", merge._ENTRY+"?id=1#preview",
                    merge._ENTRY+"?id=1&mock=1", merge._ENTRY+"?id=１",
                    merge._ENTRY.replace("https:", "http:")+"?id=1",
                    merge._ENTRY.replace("game.y.qq.com", "game.y.qq.com.invalid")+"?id=1",
                    merge._ENTRY.replace("game.y.qq.com", "user:secret@game.y.qq.com")+"?id=1"):
            with self.subTest(url=url), self.assertRaises(merge.MergeGameError):
                merge.parse_merge_target(url)


class StartAndResultsTests(unittest.TestCase):
    def test_only_public_rule_fields_cross_into_node(self):
        raw=start();raw["session_key"]="never send";raw["cookie"]="never send"
        raw["LevelInfos"][0]["MergeItemRules"][0]["cookie"]="never send"
        raw["LevelInfos"][0]["Award"]["cookie"]="never send"
        rules=merge._validate_start(raw)
        self.assertEqual(set(rules), {"CreatedAt", "LevelInfos", "GameConf"})
        self.assertEqual(rules["GameConf"], raw["GameConf"])
        self.assertNotIn("never send", json.dumps(rules))

    def test_protobuf_string_int64_and_optional_defaults_follow_official_host(self):
        raw=start();raw["CreatedAt"]=str(raw["CreatedAt"]);raw.pop("GameConf")
        raw["LevelInfos"][0].pop("Award")
        rules=merge._validate_start(raw)
        self.assertIsInstance(rules["CreatedAt"],int)
        self.assertEqual(rules["GameConf"]["ReviveConf"],{"MaxTimes":0,"AddSeconds":0,"ClearTopPercent":0})
        self.assertEqual(rules["LevelInfos"][0]["Award"],{"AwardNum":0,"AwardName":""})

    def test_malformed_rules_do_not_get_settled(self):
        fixtures=[]
        for path,value in ((["CreatedAt"], 1), (["LevelInfos",0,"TargetScore"],0),
                           (["LevelInfos",0,"DurationSeconds"],301),
                           (["LevelInfos",0,"MergeItemRules",0,"DropPercent"],0),
                           (["LevelInfos",0,"MergeItemRules",0,"MergeScore"],float("nan")),
                           (["GameConf","ReviveConf","MaxTimes"], True)):
            raw=start();node=raw
            for key in path[:-1]:node=node[key]
            node[path[-1]]=value;fixtures.append(raw)
        for raw in fixtures:
            with self.subTest(raw=raw), self.assertRaises(merge.MergeGameError):
                merge._validate_start(raw)

    def test_actual_result_converts_derived_fields(self):
        rules=start();result=played(rules)
        rows,passed=merge._validate_result(result,rules,7.1)
        self.assertEqual(passed,1);self.assertEqual(rows[0]["Score"],9)
        self.assertEqual(rows[0]["EndedAt"]-rows[0]["StartedAt"],7000)

    def test_unearned_pass_or_future_timestamp_is_rejected(self):
        rules=start()
        for mutation in (lambda r:r["results"][0].update(score=1),
                         lambda r:r["results"][0].update(endedAt=rules["CreatedAt"]+70000),
                         lambda r:r["results"][0].update(totalPausedDuration=500),
                         lambda r:r.update(passed_count=0)):
            result=played(rules);mutation(result)
            with self.assertRaises(merge.MergeGameError):merge._validate_result(result,rules,7.1)


class HTTPTests(unittest.TestCase):
    def test_ad_recovery_protobuf_counts_are_retained(self):
        raw = page(0)
        raw['Stamina'].update(AdvertRecoverLeftTimes='2', AdvertRecoverStamina='1')
        http = Mock()
        http.request.return_value = raw
        state = merge._state(http, '974419')
        self.assertEqual(state['ad_recovery'], {'remaining': 2, 'gain': 1, 'verified': True})

    def test_missing_or_invalid_ad_counts_stay_unknown_without_blocking_stamina(self):
        cases = [{}, {'AdvertRecoverLeftTimes': 2}, {'AdvertRecoverStamina': 1}]
        for left, gain in ((None, 1), (2, None), (True, 1), (2, True),
                           (-1, 1), (2.5, 1), (2, 0), (101, 1), (2, 11), ('bad', 1)):
            cases.append({'AdvertRecoverLeftTimes': left, 'AdvertRecoverStamina': gain})
        for extra in cases:
            with self.subTest(extra=extra):
                raw = page()
                raw['Stamina'].update(extra)
                http = Mock()
                http.request.return_value = raw
                state = merge._state(http, '974419')
                self.assertEqual(state['current'], 1)
                self.assertEqual(state['ad_recovery'],
                                 {'remaining': None, 'gain': None, 'verified': False})

    def test_omitted_zero_stamina_is_not_mistaken_for_missing_login(self):
        http=Mock();http.request.return_value={"Stamina":{"MaxStamina":1},"AntiCheatRuleID":6}
        self.assertEqual(merge._state(http,"974419")["current"],0)

    def test_platform_protocol_reuses_login_without_quick_session(self):
        client=Mock(cookie="test-cookie-only",uin=123,user_agent="fixture")
        response=Mock();response.headers={};response.read.return_value=json.dumps(page()).encode()
        response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        with patch.object(merge.urllib.request.OpenerDirector,"open",return_value=response) as call:
            result=merge.MergeHTTP(client).request("GetStartPage",{"ObjectID":"974419"})
        request=call.call_args.args[0]
        self.assertEqual(request.full_url,merge._BASE+merge._SERVICE+"GetStartPage")
        self.assertEqual(request.get_header("X-auth-ticket"),"test-cookie-only")
        self.assertEqual(json.loads(request.data),{"ObjectID":"974419"})
        self.assertEqual(result["AntiCheatRuleID"],6)

    def test_grpc_error_header_cannot_be_mistaken_for_success(self):
        response=Mock();response.headers={"grpc-status":"16"}
        response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        with patch.object(merge.urllib.request.OpenerDirector,"open",return_value=response), self.assertRaises(merge.MergeGameError) as caught:
            merge.MergeHTTP(Mock(cookie="secret",uin=1)).request("GetStartPage",{})
        self.assertNotIn("secret",str(caught.exception))

    def test_authenticated_redirects_stop_before_any_second_request(self):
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

        build_opener = urllib.request.build_opener
        for code in (301, 302, 303, 307, 308):
            for destination in ("https://evil.example/steal", "http://mapi.y.qq.com/insecure",
                                "https://mapi.y.qq.com/another-method"):
                transport = Transport(code, destination)
                with self.subTest(code=code, destination=destination), patch.object(
                        merge.urllib.request, "build_opener",
                        side_effect=lambda *handlers: build_opener(*handlers, transport)):
                    with self.assertRaises(merge.MergeGameError) as caught:
                        merge.MergeHTTP(Mock(cookie="private-cookie", uin=123)).request("StartGame", {})
                self.assertEqual(len(transport.requests), 1)
                self.assertEqual(transport.requests[0].get_header("Cookie"), "private-cookie")
                self.assertEqual(transport.requests[0].get_header("X-auth-ticket"), "private-cookie")
                self.assertNotIn("private-cookie", str(caught.exception))
                self.assertNotIn(destination, str(caught.exception))

    def test_heartbeat_uses_actual_order_rule_and_server_interval(self):
        http=Mock();http.request.return_value={"RetCode":0,"NextHeartbeatMs":1250}
        self.assertEqual(merge._heartbeat(http,6,"actual-order"),1.25)
        http.request.assert_called_once_with("ReportHeartbeat",{"RuleId":6,"UniqueId":"actual-order"})
        http.request.return_value={"RetCode":"0","NextHeartbeatMs":"2500"}
        self.assertEqual(merge._heartbeat(http,6,"actual-order"),2.5)
        http.request.return_value={"RetCode":1}
        with self.assertRaises(merge.MergeGameError):merge._heartbeat(http,6,"actual-order")
        http.request.return_value={}
        with self.assertRaises(merge.MergeGameError):merge._heartbeat(http,6,"actual-order")

    def test_play_continues_when_heartbeat_is_rejected_like_official_client(self):
        http=Mock();http.request.side_effect=merge.MergeGameError("heartbeat rejected")
        class Runner:
            def __init__(self):self.sent=None
            def send(self,rules):self.sent=rules
            def receive(self,timeout):return {"results":[1]} if self.sent else None
        runner=Runner();rules=start()
        result,elapsed=merge._play(http,runner,rules,{"rule":6},"actual-order")
        self.assertEqual(result,{"results":[1]})
        self.assertGreaterEqual(elapsed,0)
        self.assertEqual(runner.sent,rules)


class ExecutionTests(unittest.TestCase):
    def execution(self, *, passed=True, stamina_after=0):
        raw=start();http=Mock();runner=Mock()
        outputs=[page(),{"OrderID":"actual-server-order"},raw]
        if passed:outputs.append({"PassedLevelCount":1,"TotalLevel":1,"Award":{"AwardNum":5}})
        outputs.append(page(stamina_after));http.request.side_effect=outputs
        with (patch.object(merge,"MergeHTTP",return_value=http),patch.object(merge,"_prepare_runner",return_value=["fixture-node"]),
              patch.object(merge,"_Runner",return_value=runner),patch.object(merge,"_play",return_value=(played(raw,passed),7.1))):
            result=merge.play_free_merge_game(Mock(),"974419")
        return result,http,runner

    def test_success_requires_settlement_and_independent_stamina_readback(self):
        result,http,runner=self.execution()
        self.assertTrue(result["confirmed"]);self.assertEqual(result["award"],5)
        self.assertEqual([call.args[0] for call in http.request.call_args_list],
                         ["GetStartPage","GenerateOrderID","StartGame","SettleGame","GetStartPage"])
        runner.close.assert_called_once()

    def test_no_stamina_change_is_not_confirmed(self):
        result,_,_=self.execution(stamina_after=1)
        self.assertFalse(result["confirmed"]);self.assertTrue(result["settled"])

    def test_zero_pass_never_calls_settlement_like_official_runtime(self):
        result,http,_=self.execution(passed=False)
        self.assertFalse(result["settled"]);self.assertEqual(result["passed_levels"],0)
        self.assertNotIn("SettleGame",[call.args[0] for call in http.request.call_args_list])

    def test_no_free_stamina_does_not_prepare_or_write(self):
        http=Mock();http.request.return_value=page(0)
        with patch.object(merge,"MergeHTTP",return_value=http),patch.object(merge,"_prepare_runner") as prepare:
            result=merge.play_free_merge_game(Mock(),"974419")
        self.assertEqual(result["played"],0);prepare.assert_not_called();http.request.assert_called_once()
        self.assertIn('广告恢复额度尚未确认', result['message'])

    def test_zero_stamina_preserves_free_ad_recoveries_without_any_write(self):
        raw = page(0)
        raw['Stamina'].update(AdvertRecoverLeftTimes=2, AdvertRecoverStamina=1)
        http = Mock()
        http.request.return_value = raw
        with (patch.object(merge, 'MergeHTTP', return_value=http),
              patch.object(merge, '_prepare_runner') as prepare):
            result = merge.play_free_merge_game(Mock(), '974419')
        self.assertEqual(result['played'], 0)
        self.assertEqual(result['ad_recovery']['remaining'], 2)
        self.assertIn('2 次免费广告恢复', result['message'])
        self.assertIn('真实广告流程尚未接通', result['message'])
        prepare.assert_not_called()
        http.request.assert_called_once_with('GetStartPage', {'ObjectID': '974419'})

    def test_explicitly_zero_ad_recovery_is_distinct_from_unknown(self):
        raw = page(0)
        raw['Stamina'].update(AdvertRecoverLeftTimes=0, AdvertRecoverStamina=0)
        http = Mock()
        http.request.return_value = raw
        with (patch.object(merge, 'MergeHTTP', return_value=http),
              patch.object(merge, '_prepare_runner') as prepare):
            result = merge.play_free_merge_game(Mock(), '974419')
        self.assertEqual(result['ad_recovery'], {'remaining': 0, 'gain': 0, 'verified': True})
        self.assertIn('当前广告恢复次数也为 0', result['message'])
        prepare.assert_not_called()
        http.request.assert_called_once()

    def test_missing_dependency_stops_before_any_game_write(self):
        http=Mock();http.request.return_value=page()
        with (patch.object(merge,"MergeHTTP",return_value=http),
              patch.object(merge,"_prepare_runner",side_effect=merge.MergeGameError("missing node"))):
            with self.assertRaises(merge.MergeGameError) as caught:merge.play_free_merge_game(Mock(),"974419")
        self.assertFalse(caught.exception.changed);http.request.assert_called_once()

    def test_uncertain_start_is_not_retried_and_marks_changed(self):
        http=Mock();http.request.side_effect=[page(),{"OrderID":"real-order"},merge.MergeGameError("uncertain")]
        runner=Mock()
        with (patch.object(merge,"MergeHTTP",return_value=http),patch.object(merge,"_prepare_runner",return_value=[]),
              patch.object(merge,"_Runner",return_value=runner)):
            with self.assertRaises(merge.MergeGameError) as caught:merge.play_free_merge_game(Mock(),"974419")
        self.assertTrue(caught.exception.changed);self.assertEqual(http.request.call_count,3);runner.close.assert_called_once()


class OfficialPhysicsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.paths import DATA_ROOT
        cls.assets=[DATA_ROOT/"qq_tasks"/"merge_assets"/item[0] for item in merge._ASSETS]
        cls.node=shutil.which("node")
        if not cls.node or not all(path.is_file() for path in cls.assets):
            raise unittest.SkipTest("Official pinned assets/Node not cached; unit tests never download dependencies")

    def command(self):
        return [self.node,str(merge._RUNNER),*(str(path) for path in self.assets)]

    def test_official_runtime_real_collision_scoring_and_top_medal_removal(self):
        result=subprocess.run([*self.command(),"--probe"],capture_output=True,text=True,encoding="utf-8",
                              timeout=20,creationflags=merge._creation_flags())
        self.assertEqual(result.returncode,0,result.stdout)
        data=json.loads(result.stdout);self.assertTrue(data["top_medal_removed"])
        self.assertEqual(data["score"],9);self.assertEqual(data["physical_merges"],7)
        self.assertEqual(data["unequal_contact_score"],0)

    def test_tampered_official_asset_fails_without_evaluation(self):
        with tempfile.TemporaryDirectory() as temporary:
            fake=Path(temporary)/"engine.js";fake.write_text("throw new Error('must not execute')")
            result=subprocess.run([self.node,str(merge._RUNNER),str(fake),str(self.assets[1]),"--probe"],
                capture_output=True,text=True,encoding="utf-8",timeout=10,creationflags=merge._creation_flags())
        self.assertNotEqual(result.returncode,0);self.assertIn("error",json.loads(result.stdout))

    def test_actual_runner_measures_real_time_and_natural_physics(self):
        runner=merge._Runner(self.command())
        rules=start();began=time.monotonic()
        try:
            runner.send(rules)
            result=runner.receive(15)
            elapsed=time.monotonic()-began
        finally:
            runner.close()
        self.assertIsNotNone(result);self.assertGreater(elapsed,5)
        self.assertLess(abs(result["elapsed_ms"]-elapsed*1000),300)
        rows,passed=merge._validate_result(result,rules,elapsed)
        self.assertEqual(passed,1);self.assertGreaterEqual(rows[0]["Score"],rules["LevelInfos"][0]["TargetScore"])
        self.assertGreater(result["merges"],0)
        self.assertGreaterEqual(rows[0]["Score"],result["merges"])
        self.assertLessEqual(rows[0]["Score"],result["merges"]*3)
        self.assertGreater(rows[0]["EndedAt"]-rows[0]["StartedAt"],5000)


if __name__=="__main__":unittest.main()
