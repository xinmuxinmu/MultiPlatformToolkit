import io
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import tower_game as tower


class Clock:
    def __init__(self):
        self.value = 100.0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class Response(io.BytesIO):
    def __init__(self, data, *, status=200, headers=None):
        super().__init__(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.status = status
        self.headers = headers or {}


class Client:
    cookie = "uin=123456; qqmusic_key=PRIVATE_TOKEN"
    uin = "123456"
    user_agent = "QQ_HTTP_TEST"


def state(remaining, floor=100, score=2000):
    return {"LeftPlayTimes": remaining,
            "TotalData": {"TotalFloor": str(floor), "TotalScore": str(score)}}


class TowerParserTests(unittest.TestCase):
    def test_official_medal_target(self):
        url = tower._ENTRY + "?singerId=974419&source=medal&type=xzgl&_button=2"
        self.assertEqual(tower.parse_tower_target(url), "974419")
        self.assertEqual(tower.parse_tower_target(url.replace("&", "&amp;")), "974419")

    def test_invalid_origins_and_ambiguous_parameters(self):
        suffix = "?singerId=974419&source=medal"
        invalid = [tower._ENTRY.replace("https:", "http:") + suffix,
                   tower._ENTRY.replace("game.y.qq.com", "game.y.qq.com.evil.test") + suffix,
                   tower._ENTRY.replace("game.y.qq.com", "x@game.y.qq.com") + suffix,
                   tower._ENTRY.replace("game.y.qq.com", "game.y.qq.com:444") + suffix,
                   tower._ENTRY + suffix + "&singerId=1",
                   tower._ENTRY + suffix + "&redirect=https://example.com",
                   tower._ENTRY + suffix + "#fragment",
                   tower._ENTRY + "?singerId=0&source=medal",
                   tower._ENTRY + "?singerId=1&source=unknown",
                   tower._ENTRY + "?singerId=1",
                   tower._ENTRY + suffix + "\n",
                   tower._ENTRY + suffix + "&type=other",
                   tower._ENTRY + suffix + "&_button=" + "x" * 3000]
        for url in invalid:
            with self.subTest(url=url):
                with self.assertRaises(tower.TowerGameError):
                    tower.parse_tower_target(url)


class TowerEngineTests(unittest.TestCase):
    def game(self, hearts=3, revive=1):
        clock = Clock()
        return tower._TowerGame(hearts, revive, clock=clock.now, sleep=clock.sleep)

    def test_complete_measured_trajectory_naturally_exhausts_hearts(self):
        game = self.game()
        result = game.play()
        self.assertEqual(result["floor"], 3)
        self.assertEqual(result["score"], 45)
        self.assertEqual(result["drops"], 6)
        self.assertGreaterEqual(result["elapsed_ms"], 5700)
        self.assertEqual([t["judgement"] for t in game.trace],
                         ["perfect", "miss", "perfect", "miss", "perfect", "miss"])
        self.assertEqual(game.hearts, 0)
        self.assertEqual(game.phase, "settling")
        self.assertTrue(all(t["floor"] < 4 for t in game.trace))
        self.assertGreater(game.trace[0]["offset"], 150)
        self.assertLess(game.trace[1]["offset"], -150)
        self.assertEqual(game.trace[1]["overlap"], 0)

    def test_configured_hearts_drive_result_instead_of_fixed_score(self):
        for hearts in (1, 2, 3):
            with self.subTest(hearts=hearts):
                game = self.game(hearts=hearts, revive=0)
                result = game.play()
                self.assertEqual(result["score"], 15 * hearts)
                self.assertEqual(result["floor"], hearts)
                self.assertEqual(result["drops"], 2 * hearts)
                self.assertEqual(game.phase, "settling")

    def test_source_judgement_thresholds(self):
        expected = [(1, "perfect"), (.9, "perfect"), (.899, "good"),
                    (.7, "good"), (.699, "warning"), (.6, "warning"), (.599, "miss")]
        for overlap, judgement in expected:
            self.assertEqual(tower._judgement(overlap), judgement)

    def test_source_collapse_threshold(self):
        self.assertFalse(tower._collapse([], 9999, .8))
        blocks = [{"collapse": 0}]
        self.assertFalse(tower._collapse(blocks, 20, .8))
        self.assertTrue(tower._collapse(blocks, 100, .8))

    def test_entering_unsupported_motion_does_not_return_a_result(self):
        game = self.game()
        game.floor = 4
        with self.assertRaisesRegex(tower.TowerGameError, "摆动/风"):
            game.play()
        self.assertFalse(game.trace)

    def test_invalid_start_rules_fail(self):
        invalid = [{"Rule": {"HitPoint": 4}}, {"Rule": "invalid"},
                   {"Rule": {"TowerLandingConfList": [
                       {"StartFloor": 0, "NormalLandingAngle": 5, "DangerLandingAngle": 6}]}}]
        for data in invalid:
            with self.subTest(data=data):
                with self.assertRaises(tower.TowerGameError):
                    tower._rules(data)
        self.assertEqual(tower._rules({}), (3, 1))
        self.assertEqual(tower._rules({"Rule": {"MaxReviveTimes": None}}), (3, 1))
        self.assertEqual(tower._rules({"Rule": {"HitPoint": 2, "MaxReviveTimes": 0}}), (2, 0))
        self.assertEqual(tower._rules({"Rule": {"HitPoint": "3", "MaxReviveTimes": "0"}}), (3, 0))
        self.assertEqual(tower._rules({"Rule": {"TowerLandingConfList": [
            {"StartFloor": "0", "NormalLandingAngle": "0.8", "DangerLandingAngle": "1"}]}}), (3, 1))

    def test_uncertain_collapse_does_not_submit_or_truncate(self):
        game = self.game()
        game.blocks = [{"offset": 160, "collapse": 1000}]
        game.floor = 1
        with patch.object(tower, "_collapse", return_value=True):
            with self.assertRaisesRegex(tower.TowerGameError, "倒塌"):
                game.play()
        self.assertEqual(game.floor, 1)
        self.assertEqual(game.score, 0)


class TowerFlowTests(unittest.TestCase):
    def run_flow(self, replies, *, engine=None):
        calls = []
        self.flow_calls = calls

        def request(_self, method, data):
            calls.append((method, data))
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with patch.object(tower.TowerHTTP, "request", request), \
                patch.object(tower, "_verify_assets") as assets, \
                patch.object(tower.time, "sleep") as sleep, \
                patch.object(tower, "_TowerGame") as game:
            self.flow_sleep = sleep
            game.return_value.play.return_value = engine or {
                "floor": 2, "score": 30, "elapsed_ms": 4000, "drops": 4}
            result = tower.play_free_tower_game(Client(), "974419")
        return result, calls, assets.call_count, game.call_count

    def test_no_stamina_is_readonly_without_assets_or_order(self):
        result, calls, assets, engines = self.run_flow([state(0)])
        self.assertEqual([c[0] for c in calls], ["GetStartPage"])
        self.assertEqual(assets, 0)
        self.assertEqual(engines, 0)
        self.assertTrue(result["already"])
        self.assertEqual(result["played"], 0)

    def test_omitted_protobuf_zero_scalars_are_readonly(self):
        result, calls, assets, engines = self.run_flow([{}])
        self.assertEqual(result["remaining"], 0)
        self.assertEqual([c[0] for c in calls], ["GetStartPage"])
        self.assertEqual((assets, engines), (0, 0))

    def test_string_protobuf_zero_stamina_is_readonly(self):
        result, calls, assets, engines = self.run_flow([state("0", floor=0, score=0)])
        self.assertEqual(result["remaining"], 0)
        self.assertEqual([c[0] for c in calls], ["GetStartPage"])
        self.assertEqual((assets, engines), (0, 0))

    def test_settlement_uses_actual_local_result_once(self):
        result, calls, assets, engines = self.run_flow([
            state(2), {"OrderID": "order-1"}, {"Rule": {"HitPoint": 2}},
            {"SettleStatus": 1, "SettleData": {"Floor": "2", "Score": "30", "RewardNum": 3}},
            state(1, floor=102, score=2030)])
        self.assertEqual(assets, 1)
        self.assertEqual(engines, 1)
        self.assertEqual([c[0] for c in calls],
                         ["GetStartPage", "GenerateOrderID", "StartGame", "SettleGame", "GetStartPage"])
        self.assertEqual(calls[2][1], {"OrderID": "order-1", "ObjectID": "974419", "Source": "medal"})
        self.assertEqual(calls[3][1]["SettleInfo"], {"Score": "30", "Floor": "2", "TowerStatus": 0})
        self.assertTrue(result["verified"])
        self.assertEqual(result["earned"], 3)
        self.flow_sleep.assert_not_called()

    def test_collapsed_tower_reports_status_one(self):
        result, calls, _, _ = self.run_flow([
            state(2), {"OrderID": "order-1"}, {"Rule": {"HitPoint": 2}},
            {"SettleStatus": 1, "SettleData": {"Floor": "2", "Score": "30", "RewardNum": 3}},
            state(1, floor=102, score=2030)],
            engine={"floor": 2, "score": 30, "elapsed_ms": 4000, "drops": 4,
                    "collapsed": True})
        self.assertEqual(calls[3][1]["SettleInfo"],
                         {"Score": "30", "Floor": "2", "TowerStatus": 1})
        self.assertTrue(result["verified"])

    def test_stale_homepage_then_synced_only_rechecks_reads(self):
        result, calls, _, _ = self.run_flow([
            state(1), {"OrderID": "order-1"}, {},
            {"SettleStatus": 1, "SettleData": {"Floor": 2, "Score": 30}},
            state(1), state(0, floor=100, score=2000), state(0, floor=102, score=2030)])
        self.assertTrue(result["verified"])
        self.assertEqual([c[0] for c in calls], [
            "GetStartPage", "GenerateOrderID", "StartGame", "SettleGame",
            "GetStartPage", "GetStartPage", "GetStartPage"])
        self.assertEqual([c.args for c in self.flow_sleep.call_args_list], [(1,), (2,)])

    def test_first_delayed_homepage_sync_stops_without_second_delay(self):
        result, calls, _, _ = self.run_flow([
            state(1), {"OrderID": "order-1"}, {},
            {"SettleStatus": 1, "SettleData": {"Floor": 2, "Score": 30}},
            state(1), state(0, floor=102, score=2030)])
        self.assertTrue(result["verified"])
        self.assertEqual([c[0] for c in calls].count("GetStartPage"), 3)
        self.flow_sleep.assert_called_once_with(1)

    def test_bad_settlement_never_retries_or_reopens(self):
        calls = []
        replies = [state(1), {"OrderID": "order-1"}, {},
                   {"SettleStatus": 0, "SettleData": {"Floor": "2", "Score": "30"}}]
        def request(_self, method, data):
            calls.append(method)
            return replies.pop(0)
        with patch.object(tower.TowerHTTP, "request", request), \
                patch.object(tower, "_verify_assets"), patch.object(tower, "_TowerGame") as game:
            game.return_value.play.return_value = {"floor": 2, "score": 30}
            with self.assertRaises(tower.TowerGameError) as error:
                tower.play_free_tower_game(Client(), "974419")
        self.assertTrue(error.exception.changed)
        self.assertEqual(calls.count("SettleGame"), 1)
        self.assertEqual(calls.count("StartGame"), 1)
        self.assertEqual(calls.count("GetStartPage"), 1)
        self.assertFalse(error.exception.readback["settled_confirmed"])
        self.assertNotIn("after", error.exception.readback)

    def test_unconfirmed_cumulative_state_is_not_success(self):
        with self.assertRaises(tower.TowerGameError) as error:
            self.run_flow([state(1), {"OrderID": "order-1"}, {},
                           {"SettleStatus": 1, "SettleData": {"Floor": 2, "Score": 30}},
                           state(1), state(1), state(1)])
        self.assertTrue(error.exception.changed)
        self.assertEqual(error.exception.readback, {
            "before": {"remaining": 1, "floor": 100, "score": 2000},
            "after": {"remaining": 1, "floor": 100, "score": 2000},
            "result": {"floor": 2, "score": 30, "elapsed_ms": 4000, "drops": 4},
            "settled_confirmed": True})
        self.assertEqual([c[0] for c in self.flow_calls].count("GetStartPage"), 4)
        self.assertEqual([c.args for c in self.flow_sleep.call_args_list], [(1,), (2,)])
        self.assertNotIn("order-1", json.dumps(error.exception.readback))
        self.assertNotIn("PRIVATE_TOKEN", json.dumps(error.exception.readback))

    def test_read_transport_error_stops_without_another_read(self):
        with self.assertRaises(tower.TowerGameError) as error:
            self.run_flow([state(1), {"OrderID": "order-1"}, {},
                           {"SettleStatus": 1, "SettleData": {"Floor": 2, "Score": 30}},
                           tower.TowerGameError("read_unconfirmed")])
        self.assertTrue(error.exception.readback["settled_confirmed"])
        self.assertNotIn("after", error.exception.readback)
        self.assertEqual([c[0] for c in self.flow_calls].count("GetStartPage"), 2)
        self.flow_sleep.assert_not_called()

    def test_delayed_read_error_stops_and_keeps_last_numeric_snapshot(self):
        with self.assertRaises(tower.TowerGameError) as error:
            self.run_flow([state(1), {"OrderID": "order-1"}, {},
                           {"SettleStatus": 1, "SettleData": {"Floor": 2, "Score": 30}},
                           state(1), tower.TowerGameError("read_unconfirmed")])
        self.assertEqual(error.exception.readback["after"],
                         {"remaining": 1, "floor": 100, "score": 2000})
        self.assertEqual([c[0] for c in self.flow_calls].count("GetStartPage"), 3)
        self.flow_sleep.assert_called_once_with(1)

    def test_invalid_read_state_is_not_polled(self):
        with self.assertRaises(tower.TowerGameError) as error:
            self.run_flow([state(1), {"OrderID": "order-1"}, {},
                           {"SettleStatus": 1, "SettleData": {"Floor": 2, "Score": 30}},
                           {"LeftPlayTimes": "unknown"}])
        self.assertTrue(error.exception.readback["settled_confirmed"])
        self.assertEqual([c[0] for c in self.flow_calls].count("GetStartPage"), 2)
        self.flow_sleep.assert_not_called()

    def test_uncertain_settlement_stops_without_readback_or_rewrite(self):
        with self.assertRaises(tower.TowerGameError) as error:
            self.run_flow([state(1), {"OrderID": "order-1"}, {},
                           tower.TowerGameError("settlement_unconfirmed", changed=True)])
        self.assertFalse(error.exception.readback["settled_confirmed"])
        self.assertNotIn("after", error.exception.readback)
        self.assertEqual([c[0] for c in self.flow_calls],
                         ["GetStartPage", "GenerateOrderID", "StartGame", "SettleGame"])
        self.flow_sleep.assert_not_called()

    def test_version_failure_happens_before_order(self):
        with patch.object(tower.TowerHTTP, "request", return_value=state(1)) as request, \
                patch.object(tower, "_verify_assets", side_effect=tower.TowerGameError("version")):
            with self.assertRaises(tower.TowerGameError):
                tower.play_free_tower_game(Client(), "974419")
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0], "GetStartPage")

    def test_uncovered_start_rule_never_reaches_settlement(self):
        calls = []
        replies = [state(1), {"OrderID": "order-1"}, {"Rule": {"HitPoint": 4}}]
        def request(_self, method, data):
            calls.append(method)
            return replies.pop(0)
        with patch.object(tower.TowerHTTP, "request", request), patch.object(tower, "_verify_assets"):
            with self.assertRaises(tower.TowerGameError) as error:
                tower.play_free_tower_game(Client(), "974419")
        self.assertTrue(error.exception.changed)
        self.assertNotIn("SettleGame", calls)
        self.assertEqual(calls.count("StartGame"), 1)


class TowerAssetTests(unittest.TestCase):
    def test_both_version_hashes_and_entry_are_checked(self):
        assets = (("test.js", hashlib.sha256(b"rules").hexdigest()),
                  ("test.css", hashlib.sha256(b"geometry").hexdigest()))
        calls = []
        replies = [b"test.js test.css", b"rules", b"geometry"]
        class Opener:
            def open(self, url, timeout):
                calls.append(url)
                return Response(replies.pop(0))
        with patch.object(tower, "_ASSETS", assets), \
                patch.object(tower.urllib.request, "build_opener", return_value=Opener()):
            tower._verify_assets()
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(type(url) is str for url in calls))

    def test_tampered_asset_stops_without_accepting_new_rules(self):
        replies = [b"test.js", b"changed"]
        class Opener:
            def open(self, url, timeout):
                return Response(replies.pop(0))
        with patch.object(tower, "_ASSETS", (("test.js", hashlib.sha256(b"rules").hexdigest()),)), \
                patch.object(tower.urllib.request, "build_opener", return_value=Opener()):
            with self.assertRaises(tower.TowerGameError) as error:
                tower._verify_assets()
        self.assertFalse(error.exception.changed)


class TowerHTTPTests(unittest.TestCase):
    def test_actual_request_headers_path_and_body(self):
        captured = []
        class Opener:
            def open(self, request, timeout):
                captured.append(request)
                return Response(state(0))
        with patch.object(tower.urllib.request, "build_opener", return_value=Opener()):
            result = tower.TowerHTTP(Client()).request("GetStartPage", {"ObjectID": "974419"})
        req = captured[0]
        self.assertEqual(req.full_url, tower._BASE + "GetStartPage")
        self.assertEqual(req.headers["X-gopen-app-id"], "30000061")
        self.assertEqual(req.headers["X-auth-ticket"], Client.cookie)
        self.assertEqual(json.loads(req.data), {"ObjectID": "974419"})
        self.assertEqual(result["LeftPlayTimes"], 0)

    def test_redirects_are_disabled(self):
        handler = tower._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "moved", {}, "https://evil.test/"))

    def test_safe_error_does_not_disclose_auth_or_retry(self):
        class Opener:
            count = 0
            def open(self, request, timeout):
                self.count += 1
                raise OSError(Client.cookie)
        opener = Opener()
        with patch.object(tower.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(tower.TowerGameError) as error:
                tower.TowerHTTP(Client()).request("StartGame", {})
        self.assertEqual(opener.count, 1)
        self.assertTrue(error.exception.changed)
        self.assertNotIn("PRIVATE_TOKEN", str(error.exception))

    def test_grpc_error_is_not_treated_as_success(self):
        class Opener:
            def open(self, request, timeout):
                return Response(state(0), headers={"grpc-status": "7"})
        with patch.object(tower.urllib.request, "build_opener", return_value=Opener()):
            with self.assertRaises(tower.TowerGameError):
                tower.TowerHTTP(Client()).request("GetStartPage", {})


if __name__ == "__main__":
    unittest.main()
