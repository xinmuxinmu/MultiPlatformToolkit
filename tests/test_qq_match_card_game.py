import hashlib
import io
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import match_card_game as game
from modules.qq_tasks import match_card_rules as rules


FIXTURES = Path(__file__).parent / "fixtures" / "qq_match_card"


class Clock:
    def __init__(self):
        self.value = 100.0
        self.sleeps = []

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds

    def wall(self):
        return 1_800_000_000 + self.value


def maps():
    return {level: rules.parse_map_asset((FIXTURES / f"level_{level}.json").read_bytes(), level)
            for level in (1, 2)}


def start_info(duration1=60, duration2=300):
    return {"CreatedAt": 1_800_000_000_000, "LevelInfos": [
        {"LevelNo": level, "DurationSeconds": duration, "CardList": [
            {"CardID": str(i), "ThumbnailImgLink": f"https://y.qq.com/{i}.jpg"}
            for i in range(15)]}
        for level, duration in ((1, duration1), (2, duration2))], "GlobalConf": {}}


def task(**updates):
    value = {"TaskID": 1, "UniqueID": "task-1", "TaskType": 15,
             "TotalTimes": 0, "AchievedTimes": 0,
             "Btn": {"ContentType": "", "Content": "", "Scheme": game._ENTRY +
                     "?_button=1&_hidehd=1&_miniplayer=1&biz=lyrics&cardPoolId=974419-1"}}
    value.update(updates)
    return value


def home(balance=1):
    return {"SVipPoolInfo": {"SVipPool": False, "SinglePrice": 0, "TenPrice": 0},
            "StatusInfo": {"Status": 0}, "RemainDraws": balance}


class Client:
    cookie = "uin=123456; qqmusic_key=PRIVATE_TOKEN"
    uin = "123456"
    user_agent = "QQ_HTTP_TEST"

    def __init__(self, before=1, after=6, tasks_before=None, tasks_after=None,
                 homes=None, tasks=None):
        self.medal_calls = []
        self.home_responses = [home(before), home(after)] if homes is None else list(homes)
        self.task_responses = ([tasks_before or [task()], tasks_after or [task()]]
                               if tasks is None else list(tasks))

    def _medal_call(self, module, method, param):
        self.medal_calls.append((module, method, param))
        if method == "GetCardHomepage":
            return 0, self.home_responses.pop(0)
        if method == "GetTaskList":
            return 0, {"Svip": True, "TaskList": self.task_responses.pop(0)}
        raise AssertionError("unexpected medal method")


class Response(io.BytesIO):
    def __init__(self, value, status=200, headers=None):
        super().__init__(value if isinstance(value, bytes) else json.dumps(value).encode())
        self.status = status
        self.headers = headers or {}


class HeartbeatHTTP:
    def __init__(self, clock, interval=3000, latency=0, failure=False):
        self.clock, self.interval, self.latency = clock, interval, latency
        self.failure = failure
        self.calls = []

    def request(self, method, param):
        self.calls.append((self.clock.now(), method, dict(param)))
        if method != "ReportHeartbeat":
            raise AssertionError("unexpected game method")
        self.clock.value += self.latency
        if self.failure:
            raise game.MatchCardGameError("heartbeat unknown")
        return {"RetCode": 0, "NextHeartbeatMs": self.interval}


class TargetTests(unittest.TestCase):
    def test_actual_lyrics_task_total_zero_is_valid(self):
        row = task()
        self.assertEqual(game.parse_match_card_target(row["Btn"]["Scheme"]), "974419-1")
        self.assertIs(game._task([row], "974419-1"), row)
        self.assertEqual(game.parse_match_card_target(row["Btn"]["Scheme"].replace("&", "&amp;")),
                         "974419-1")

    def test_invalid_origins_biz_and_ambiguous_query_are_rejected(self):
        url = task()["Btn"]["Scheme"]
        values = [url.replace("https:", "http:"), url.replace("game.y.qq.com", "game.y.qq.com.evil.test"),
                  url.replace("game.y.qq.com", "name@game.y.qq.com"),
                  url.replace("game.y.qq.com", "game.y.qq.com:444"), url + "#x",
                  url + "&cardPoolId=1-1", url + "&biz=lyrics", url + "&useHistory=1",
                  url.replace("biz=lyrics", "biz=star"), url.replace("974419-1", "0-1"),
                  url.replace("_button=1", "_button=bogus"), url + "\n"]
        for value in values:
            with self.subTest(value=value), self.assertRaises(game.MatchCardGameError):
                game.parse_match_card_target(value)

    def test_real_task_identity_and_progress_are_required(self):
        invalid = [task(TaskID=True), task(UniqueID=""), task(TaskType="15"),
                   task(AchievedTimes=1), task(AchievedTimes=False), task(TotalTimes=2),
                   task(TotalTimes="0"), task(Btn={**task()["Btn"], "Content": "unknown"})]
        for row in invalid:
            with self.subTest(row=row), self.assertRaises(game.MatchCardGameError):
                game._task([row], "974419-1")
        with self.assertRaises(game.MatchCardGameError):
            game._task([task(), task()], "974419-1")
        with self.assertRaises(game.MatchCardGameError):
            game._task([task()], "2-1")


class SessionTests(unittest.TestCase):
    def session(self, **kwargs):
        clock = Clock()
        http = HeartbeatHTTP(clock, **kwargs)
        session = game._MatchSession(http, "private-order", 7, clock=clock.now, sleep=clock.sleep,
                                     wall_clock=clock.wall, rng=random.Random(0).random)
        return session, http, clock

    def test_two_production_boards_replayed_once_in_actual_animation_time(self):
        session, http, clock = self.session()
        with patch.object(rules, "build_board", wraps=rules.build_board) as build, \
                patch.object(rules, "solve", wraps=rules.solve) as solve:
            result = session.play(start_info(), maps())
        self.assertEqual((build.call_count, solve.call_count), (2, 2))
        self.assertTrue(result["clear_info"]["IsClear"])
        self.assertEqual(result["clear_info"]["LevelNo"], 2)
        self.assertEqual((result["clicks"], result["eliminated"], result["levels_cleared"]), (327, 327, 2))
        minimum_playing = (327 * rules.CLICK_FLIGHT_SECONDS +
                           sum(game._ENTRANCE_SECONDS.values())) * 1000
        self.assertGreaterEqual(result["playing_ms"], int(minimum_playing) - 1)
        self.assertAlmostEqual(result["clear_info"]["PauseTime"], game._UPGRADE_SECONDS * 1000, delta=1)
        self.assertLessEqual(result["peak_slots"], 7)
        self.assertEqual(result["heartbeat_count"], len(http.calls))
        self.assertGreater(len(http.calls), 40)
        self.assertEqual(http.calls[0][0], 100)
        self.assertTrue(all(c[1:] == ("ReportHeartbeat", {"RuleId": 7, "UniqueId": "private-order"})
                            for c in http.calls))
        self.assertEqual(result["clear_info"]["ClearTime"], int(clock.wall() * 1000))
        self.assertNotIn("private-order", repr(result))

    def test_heartbeat_schedule_subtracts_real_request_latency(self):
        session, http, _clock = self.session(interval=1000, latency=0.2)
        session._wait(3.1)
        self.assertEqual([round(c[0], 6) for c in http.calls], [100, 101, 102, 103])
        self.assertEqual(session.heartbeats, 4)

    def test_heartbeat_interval_fallback_and_positive_server_update(self):
        for value in (None, 0, "", "bad", -1, float("inf"), True):
            session, http, _clock = self.session(interval=value)
            session._wait(3.1)
            self.assertEqual([c[0] for c in http.calls], [100, 103])
        session, http, _clock = self.session(interval="1500")
        session._wait(3.1)
        self.assertEqual([c[0] for c in http.calls], [100, 101.5, 103])

    def test_natural_timeout_produces_only_actual_false_clear_info(self):
        session, _http, _clock = self.session()
        result = session.play(start_info(duration1=1), maps())
        self.assertEqual(result["clear_info"]["LevelNo"], 1)
        self.assertFalse(result["clear_info"]["IsClear"])
        self.assertEqual(result["clicks"], 0)
        self.assertEqual(result["levels_cleared"], 0)
        self.assertGreaterEqual(result["elapsed_ms"], 1000)

    def test_solver_computation_time_is_part_of_the_real_level_deadline(self):
        session, _http, clock = self.session()
        solve = rules.solve

        def slow_solve(*args, **kwargs):
            plan = solve(*args, **kwargs)
            clock.value += 90
            return plan

        with patch.object(rules, "solve", side_effect=slow_solve):
            result = session.play(start_info(duration1=60), maps())
        self.assertFalse(result["clear_info"]["IsClear"])
        self.assertEqual(result["clicks"], 0)
        self.assertGreaterEqual(result["playing_ms"], 90_000)

    def test_blocking_first_heartbeat_consumes_playing_time_and_can_timeout(self):
        session, _http, _clock = self.session(latency=2)
        result = session.play(start_info(duration1=1), maps())
        self.assertFalse(result["clear_info"]["IsClear"])
        self.assertEqual(result["clicks"], 0)
        self.assertGreaterEqual(result["playing_ms"], 2_000)
        self.assertEqual(result["clear_info"]["PauseTime"], 0)

    def test_unsolved_one_board_is_not_regenerated_or_reported_as_clear(self):
        session, _http, _clock = self.session()
        with patch.object(rules, "build_board", wraps=rules.build_board) as build, \
                patch.object(rules, "solve", return_value=None):
            with self.assertRaisesRegex(game.MatchCardGameError, "未重排"):
                session.play(start_info(), maps())
        self.assertEqual(build.call_count, 1)
        self.assertEqual(session.clicks, 0)

    def test_illegal_solver_output_never_becomes_executed_clear(self):
        session, _http, _clock = self.session()
        with patch.object(rules, "solve", return_value=(0, 0)):
            with self.assertRaises(rules.MatchRulesError):
                session.play(start_info(), maps())
        self.assertEqual(session.clicks, 0)

    def test_heartbeat_failure_stops_before_any_click(self):
        session, http, _clock = self.session(failure=True)
        with self.assertRaises(game.MatchCardGameError):
            session.play(start_info(), maps())
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(session.clicks, 0)

    def test_bad_clock_and_bad_level_config_do_not_make_results(self):
        session, _http, clock = self.session()
        clock.value -= 1
        with self.assertRaises(game.MatchCardGameError):
            session._now()
        for update in ({"CreatedAt": None}, {"LevelInfos": []},
                       {"LevelInfos": [start_info()["LevelInfos"][0]] * 2}):
            with self.subTest(update=update), self.assertRaises(game.MatchCardGameError):
                game._levels({**start_info(), **update})


class FlowTests(unittest.TestCase):
    def run_flow(self, *, client=None, remaining=1, after_remaining=0, status=1, earned=5,
                 settle_error=False, local_clear=True, rule_id=7, session_error=None,
                 write_error_method=None, order="private-order", journal_dir=None,
                 pages=None):
        client = client or Client(after=1 + earned)
        calls = []
        pages = list(pages) if pages is not None else [
            {"LeftPlayTimes": remaining, "RuleID": rule_id},
            {"LeftPlayTimes": after_remaining, "RuleID": rule_id}]
        if journal_dir is None:
            temp = tempfile.TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            journal_dir = temp.name

        def request(_self, method, param):
            calls.append((method, dict(param)))
            if method == write_error_method:
                raise game.MatchCardGameError("unknown write")
            if method == "GetStartPage":
                return pages.pop(0)
            if method == "GetRewardInfo":
                return {"RewardRule": {"RuleDesc": "free"},
                        "RewardList": [{"RewardName": "抽卡机会", "RewardNum": 5}]}
            if method == "GenerateOrderID":
                return {"OrderID": order}
            if method == "StartGame":
                return start_info()
            if method == "SettleGame":
                if settle_error:
                    raise game.MatchCardGameError("uncertain")
                return {"ClearStatus": status, "SettleInfo": {"RewardInfo": {
                    "RewardName": "抽卡机会", "RewardNum": earned}}}
            raise AssertionError(method)

        facts = {"clear_info": {"LevelNo": 2, "IsClear": local_clear,
                                  "ClearTime": 1_800_000_152_000, "PauseTime": 1536},
                 "clicks": 327, "eliminated": 327, "levels_cleared": 2,
                 "peak_slots": 6, "elapsed_ms": 152000, "playing_ms": 150464,
                 "heartbeat_count": 51}
        with patch.object(game.MatchCardHTTP, "request", request), \
                patch.object(game, "_verify_assets", return_value=maps()) as assets, \
                patch.object(game, "_MatchSession") as session:
            session.return_value.play.side_effect = session_error
            session.return_value.play.return_value = facts
            try:
                result = game.play_free_match_card_game(client, "974419-1", journal_dir=journal_dir)
            except Exception as exc:
                exc.test_calls = calls
                exc.test_client = client
                raise
        return result, calls, client, assets.call_count, session.call_count, facts

    def test_preflights_then_once_order_start_settle_and_independent_reads(self):
        result, calls, client, asset_count, session_count, facts = self.run_flow()
        self.assertEqual([c[0] for c in calls], ["GetStartPage", "GetRewardInfo",
                         "GenerateOrderID", "StartGame", "SettleGame", "GetStartPage"])
        self.assertEqual(calls[3][1], {"OrderID": "private-order", "CardPoolID": "974419-1"})
        self.assertEqual(calls[4][1], {"OrderID": "private-order", "ClearInfo": facts["clear_info"]})
        self.assertEqual([c[1] for c in client.medal_calls],
                         ["GetCardHomepage", "GetTaskList", "GetCardHomepage", "GetTaskList"])
        self.assertEqual((asset_count, session_count), (1, 1))
        self.assertTrue(result["verified"])
        self.assertTrue(result["cleared"])
        self.assertEqual(result["earned"], 5)
        self.assertEqual(result["balance_after"] - result["balance_before"], 5)
        self.assertNotIn("private-order", repr(result))
        self.assertNotIn("PRIVATE_TOKEN", repr(result))

    def test_no_remaining_is_readonly_without_order_asset_or_session(self):
        result, calls, client, asset_count, session_count, _facts = self.run_flow(remaining=0)
        self.assertTrue(result["already"])
        self.assertEqual(result["played"], 0)
        self.assertEqual((asset_count, session_count), (0, 0))
        self.assertEqual([c[0] for c in calls], ["GetStartPage"])
        self.assertEqual(len(client.medal_calls), 2)

    def test_no_valid_rule_stops_before_order(self):
        with self.assertRaises(game.MatchCardGameError) as error:
            self.run_flow(rule_id=0)
        self.assertFalse(error.exception.changed)
        self.assertEqual([c[0] for c in error.exception.test_calls], ["GetStartPage"])

    def test_paid_or_closed_pool_and_wrong_task_never_generate_order(self):
        for mutation in (lambda h: h["SVipPoolInfo"].update(SVipPool=True),
                         lambda h: h["SVipPoolInfo"].update(SinglePrice=1),
                         lambda h: h["SVipPoolInfo"].update(TenPrice=1),
                         lambda h: h["StatusInfo"].update(Status=1)):
            client = Client()
            mutation(client.home_responses[0])
            with patch.object(game.MatchCardHTTP, "request") as request:
                with self.assertRaises(game.MatchCardGameError):
                    game.play_free_match_card_game(client, "974419-1")
                request.assert_not_called()
        with self.assertRaises(game.MatchCardGameError) as error:
            self.run_flow(client=Client(tasks_before=[task(TaskType=6)]))
        self.assertFalse(error.exception.changed)
        self.assertEqual(error.exception.test_calls, [])

    def test_unknown_settlement_reads_back_once_without_any_write_retry(self):
        with self.assertRaises(game.MatchCardGameError) as error:
            self.run_flow(settle_error=True)
        exc = error.exception
        self.assertTrue(exc.changed)
        self.assertEqual(exc.readback, {"remaining": 0, "balance": 6, "task_progress": 0})
        for method in ("GenerateOrderID", "StartGame", "SettleGame"):
            self.assertEqual(sum(c[0] == method for c in exc.test_calls), 1)
        self.assertEqual([c[1] for c in exc.test_client.medal_calls].count("GetCardHomepage"), 2)

    def test_bad_status_or_reward_and_unconfirmed_balances_are_not_success(self):
        for kwargs in ({"status": 3}, {"status": 4}, {"status": 5}, {"status": 0},
                       {"status": 2}, {"after_remaining": 1}, {"earned": 7},
                       {"client": Client(after=5)}):
            with self.subTest(kwargs=kwargs), self.assertRaises(game.MatchCardGameError) as error:
                self.run_flow(**kwargs)
            self.assertTrue(error.exception.changed)
            self.assertEqual(sum(c[0] == "SettleGame" for c in error.exception.test_calls), 1)

    def test_true_timeout_is_read_back_as_failed_game_without_new_order(self):
        result, calls, _client, _assets, _sessions, _facts = self.run_flow(
            client=Client(after=1), local_clear=False, status=2, after_remaining=1, earned=0)
        self.assertFalse(result["ok"])
        self.assertTrue(result["verified"])
        self.assertFalse(result["cleared"])
        self.assertEqual(result["earned"], 0)
        self.assertEqual(sum(c[0] == "GenerateOrderID" for c in calls), 1)

    def test_play_error_marks_changed_and_never_settles(self):
        with self.assertRaises(game.MatchCardGameError) as error:
            self.run_flow(session_error=game.MatchCardGameError("unconfirmed game"))
        self.assertTrue(error.exception.changed)
        self.assertNotIn("SettleGame", [c[0] for c in error.exception.test_calls])
        self.assertEqual(error.exception.readback,
                         {"remaining": 0, "balance": 6, "task_progress": 0})

    def test_uncertain_order_or_start_get_one_readback_without_repeating_write(self):
        for method in ("GenerateOrderID", "StartGame"):
            with self.subTest(method=method), self.assertRaises(game.MatchCardGameError) as error:
                self.run_flow(write_error_method=method)
            exc = error.exception
            self.assertTrue(exc.changed)
            self.assertEqual(sum(c[0] == method for c in exc.test_calls), 1)
            self.assertEqual(sum(c[0] == "GetStartPage" for c in exc.test_calls), 2)
            self.assertEqual(exc.readback, {"remaining": 0, "balance": 6, "task_progress": 0})
            self.assertNotIn("SettleGame", [c[0] for c in exc.test_calls])

    def test_bounded_opaque_order_is_passed_unchanged_and_controls_are_rejected(self):
        result, calls, *_rest = self.run_flow(order="opaque:order.with=punctuation")
        self.assertTrue(result["ok"])
        self.assertEqual(calls[3][1]["OrderID"], "opaque:order.with=punctuation")
        for order in ("", "   ", "unknown\norder", "x" * 1025, 123, None):
            with self.subTest(order=order), self.assertRaises(game.MatchCardGameError) as error:
                self.run_flow(order=order)
            self.assertTrue(error.exception.changed)
            self.assertNotIn("StartGame", [c[0] for c in error.exception.test_calls])

    def test_asset_change_stops_before_any_order(self):
        with tempfile.TemporaryDirectory() as journal:
            with patch.object(game, "_verify_assets", side_effect=game.MatchCardGameError("version")), \
                    patch.object(game.MatchCardHTTP, "request", side_effect=[
                        {"LeftPlayTimes": 1, "RuleID": 7},
                        {"RewardList": [{"RewardNum": 5}]}]) as request:
                with self.assertRaises(game.MatchCardGameError) as error:
                    game.play_free_match_card_game(Client(), "974419-1", journal_dir=journal)
            self.assertEqual(list(Path(journal).glob("*.json")), [])
        self.assertFalse(error.exception.changed)
        self.assertEqual([call.args[0] for call in request.call_args_list],
                         ["GetStartPage", "GetRewardInfo"])


class JournalTests(unittest.TestCase):
    """An interrupted free game is reconciled read-only and resumed at most once."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.journal = self.temp.name

    def flow(self, **kwargs):
        return FlowTests.run_flow(self, journal_dir=self.journal, **kwargs)

    def journal_files(self):
        return sorted(Path(self.journal).glob("*.json"))

    def read_journal(self):
        return json.loads(self.journal_files()[0].read_text(encoding="utf-8"))

    def test_start_is_journaled_before_write_and_success_is_verified(self):
        self.flow()
        saved = self.read_journal()
        self.assertNotIn("private-order", json.dumps(saved))
        self.assertEqual((saved["state"], saved["verified"], saved["earned"]), ("verified", True, 5))
        self.assertEqual((saved["attempts"], saved["remaining_before"], saved["balance_before"]),
                         (1, 1, 1))

    def test_unconfirmed_start_with_unchanged_readback_resumes_once(self):
        with self.assertRaises(game.MatchCardGameError) as first:
            self.flow(client=Client(before=1, after=1), after_remaining=1,
                      write_error_method="StartGame")
        self.assertTrue(first.exception.changed)
        saved = self.read_journal()
        self.assertEqual((saved["state"], saved["verified"], saved["attempts"]),
                         ("pending_verification", False, 1))
        resumed, calls, *_rest = self.flow(
            client=Client(homes=[home(1), home(1), home(6)],
                          tasks=[[task()], [task()], [task()]]),
            pages=[{"LeftPlayTimes": 1, "RuleID": 7}, {"LeftPlayTimes": 1, "RuleID": 7},
                   {"LeftPlayTimes": 0, "RuleID": 7}])
        self.assertTrue(resumed["ok"])
        self.assertTrue(resumed["verified"])
        self.assertEqual(resumed["earned"], 5)
        self.assertEqual([c[0] for c in calls],
                         ["GetStartPage", "GetStartPage", "GetRewardInfo", "GenerateOrderID",
                          "StartGame", "SettleGame", "GetStartPage"])
        saved = self.read_journal()
        self.assertEqual((saved["state"], saved["verified"], saved["attempts"]),
                         ("verified", True, 2))

    def test_changed_readback_after_unconfirmed_attempt_is_not_reopened(self):
        with self.assertRaises(game.MatchCardGameError):
            self.flow(client=Client(before=1, after=1), after_remaining=1,
                      write_error_method="StartGame")
        with self.assertRaises(game.MatchCardGameError) as again:
            self.flow(client=Client(before=1, after=6), remaining=1, after_remaining=0)
        self.assertTrue(again.exception.changed)
        self.assertEqual(again.exception.readback, {"remaining": 0, "balance": 6, "task_progress": 0})
        self.assertNotIn("GenerateOrderID", [c[0] for c in again.exception.test_calls])
        self.assertEqual(self.read_journal()["state"], "pending_verification")

    def test_second_unconfirmed_attempt_is_never_reopened(self):
        with self.assertRaises(game.MatchCardGameError):
            self.flow(client=Client(before=1, after=1), after_remaining=1,
                      write_error_method="StartGame")
        path = self.journal_files()[0]
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["attempts"] = 2
        path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaises(game.MatchCardGameError) as again:
            self.flow(client=Client(before=1, after=1), after_remaining=1)
        self.assertTrue(again.exception.changed)
        self.assertNotIn("GenerateOrderID", [c[0] for c in again.exception.test_calls])

    def test_verified_real_timeout_record_is_not_challenged_again(self):
        failed, *_rest = self.flow(local_clear=False, status=2, after_remaining=1, earned=0)
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["verified"])
        saved = self.read_journal()
        self.assertEqual((saved["state"], saved["verified"]), ("failed", True))
        again, calls, *_rest = self.flow(remaining=1, after_remaining=1)
        self.assertEqual((again["ok"], again["already"], again["played"]), (False, True, 0))
        self.assertEqual([c[0] for c in calls], ["GetStartPage"])


class TransportTests(unittest.TestCase):
    def test_production_service_app_id_and_exact_json_no_retry(self):
        opener = unittest.mock.Mock()
        opener.open.return_value = Response({"RetCode": 0})
        with patch.object(game.urllib.request, "build_opener", return_value=opener) as build:
            result = game.MatchCardHTTP(Client()).request("ReportHeartbeat",
                       {"RuleId": 7, "UniqueId": "private-order"})
        req = opener.open.call_args.args[0]
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(req.full_url, "https://mapi.y.qq.com/behavior_anti_cheat.AntiCheatApi/ReportHeartbeat")
        self.assertEqual(headers["x-gopen-app-id"], "30000057")
        self.assertEqual(headers["x-auth-app-id"], "201915")
        self.assertEqual(json.loads(req.data), {"RuleId": 7, "UniqueId": "private-order"})
        self.assertTrue(any(isinstance(x, game._NoRedirect) for x in build.call_args.args))
        self.assertEqual(result, {"RetCode": 0})
        self.assertEqual(opener.open.call_count, 1)

    def test_http_grpc_business_and_bad_json_fail_without_secret_leak(self):
        cases = [Response({}, status=302), Response({}, status=401),
                 Response({}, headers={"grpc-status": "13"}),
                 Response({}, headers={"x-error-code": "1"}), Response({"code": 1}),
                 Response({"code": False}), Response({"verifyUrl": "https://invalid.test/private"}),
                 Response(b"bad private-order PRIVATE_TOKEN"), Response([]), Response(b"x" * 2_000_001)]
        for response in cases:
            opener = unittest.mock.Mock()
            opener.open.return_value = response
            with self.subTest(response=response), \
                    patch.object(game.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(game.MatchCardGameError) as error:
                    game.MatchCardHTTP(Client()).request("SettleGame", {})
                self.assertTrue(error.exception.changed)
                self.assertNotIn("private", str(error.exception))
                self.assertNotIn("PRIVATE_TOKEN", str(error.exception))
                self.assertEqual(opener.open.call_count, 1)

    def test_public_requests_have_no_account_headers(self):
        opener = unittest.mock.Mock()
        opener.open.return_value = Response(b"public")
        with patch.object(game.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(game._public_bytes(game._ENTRY), b"public")
        headers = {k.lower() for k, _v in opener.open.call_args.args[0].header_items()}
        self.assertEqual(headers, {"user-agent"})

    def test_asset_hashes_and_both_pinned_maps_are_checked(self):
        for attr, entry in (
                ("_ASSETS", b"src/settings.2c21c.js main.4929c.js cocos2d-js-min.15c89.js"),
                ("_DECEMBER_ASSETS", b"src/settings.966db.js main.20588.js cocos2d-js-min.c0156.js")):
            release = getattr(game, attr)
            self.assertIs(game._release_assets(entry), release)
            self.assertEqual(len(release), 6)
            for _, digest in release:
                self.assertRegex(digest, r"^[a-f0-9]{64}$")
            assets = [(name, hashlib.sha256(name.encode()).hexdigest()) for name, _ in release]
            payload = {game._ROOT + name: name.encode() for name, _ in release}
            payload[game._ENTRY] = entry
            for level, (name, _digest) in rules.MAP_ASSETS.items():
                payload[game._ROOT + name] = (FIXTURES / f"level_{level}.json").read_bytes()
            with self.subTest(release=attr), patch.object(game, attr, assets), \
                    patch.object(game, "_public_bytes", side_effect=lambda url, *_: payload[url]) as read:
                self.assertEqual(set(game._verify_assets()), {1, 2})
                self.assertEqual(len(payload), read.call_count)
                for url in payload.keys() - {game._ENTRY}:
                    with patch.dict(payload, {url: payload[url] + b"changed"}):
                        read.reset_mock()
                        with self.assertRaisesRegex(game.MatchCardGameError, "校验失败.*未开局"):
                            game._verify_assets()
                        self.assertEqual(sum(c.args[0] == url for c in read.call_args_list), 1)

    def test_mixed_unknown_or_incomplete_bootstrap_never_selects_a_release(self):
        for entry in (b"src/settings.966db.js main.4929c.js cocos2d-js-min.c0156.js",
                      b"src/settings.new.js main.20588.js cocos2d-js-min.c0156.js",
                      b"src/settings.966db.js main.20588.js",
                      b"src/settings.966db.js main.20588.js cocos2d-js-min.c0156.js main.other.js"):
            with self.subTest(entry=entry), patch.object(game, "_public_bytes", return_value=entry) as read:
                with self.assertRaisesRegex(game.MatchCardGameError, "入口版本.*未开局") as error:
                    game._verify_assets()
                self.assertFalse(error.exception.changed)
                read.assert_called_once_with(game._ENTRY, 200_000)

    def test_only_transient_public_reads_are_retried_once(self):
        with patch.object(game.time, "sleep"), \
                patch.object(game, "_public_bytes", side_effect=[TimeoutError(), b"ok"]) as read:
            self.assertEqual(game._read_asset(""), b"ok")
            self.assertEqual(read.call_count, 2)
        for status, count in ((503, 2), (302, 1), (404, 1)):
            exc = urllib.error.HTTPError("https://example.org/private", status, "private", {}, None)
            with patch.object(game.time, "sleep"), patch.object(game, "_public_bytes", side_effect=exc) as read:
                with self.assertRaisesRegex(game.MatchCardGameError, "资源读取失败.*未开局") as error:
                    game._verify_assets()
                self.assertNotIn("private", str(error.exception))
                self.assertEqual(read.call_count, count)


if __name__ == "__main__":
    unittest.main()
