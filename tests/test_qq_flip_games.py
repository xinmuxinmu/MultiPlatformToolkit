"""Offline HTTP game sessions and actual local rules; no account or browser."""
from copy import deepcopy
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks.flip_games import (FlipGameError, _MemoryGame, _solve_game,
                                        parse_flip_target, play_free_flip_games)
from modules.qq_tasks import core


def state(played=0, earned=0, free=3, **extra):
    return {"config": {"enable": 1, "beginTime": 1, "endTime": 9999999999,
                       "dailyFreePlayCount": 3,
                       "difficulties": [{"difficulty": 1, "pairNum": 6}]},
            "userState": {"todayPlayedCount": played, "todayRemainCount": free,
                          "todayFreePlayUsed": played, "todayDebrisTotal": earned,
                          "globalTodayRemainCount": 99, **extra}}


def resources(count=6):
    return [{"cardID": f"card-{index}",
             "thumbnailImgLink": f"https://images.invalid/{index}.jpg"}
            for index in range(count)]


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FlipTargetTests(unittest.TestCase):
    def test_strict_official_business_and_issue(self):
        base = "https://y.qq.com/m/client/starlight_game/index.html?"
        self.assertEqual(parse_flip_target(base + "biz=singermedal&issue=974436"),
                         ("974436", "singermedal"))
        self.assertEqual(parse_flip_target(base + "biz=medalcard&issue=974419-1"),
                         ("974419-1", "medalcard"))
        for url in (base.replace("https:", "http:") + "biz=singermedal&issue=974436",
                    base.replace("y.qq.com", "y.qq.com.example.org") + "biz=singermedal&issue=974436",
                    base + "biz=medalcard&issue=974436", base + "biz=singermedal&issue=974419-1",
                    base + "biz=singercard&issue=974419-1",
                    base + "biz=singermedal&issue=974436&issue=974437",
                    base + "biz=singermedal&issue=974436&biz=medalcard",
                    base + "biz=singermedal&issue=974436&mock=1",
                    base + "biz=singermedal&issue=974436" + chr(10),
                    base + "biz=singermedal&issue=974436" + chr(127),
                    base + "biz=singermedal&issue=974436&actid=" + "a" * 2048,
                    base + "biz=singermedal&issue=974436#preview"):
            with self.subTest(url=url), self.assertRaises(FlipGameError):
                parse_flip_target(url)


class MemoryRulesTests(unittest.TestCase):
    def game(self, count=6, duration=60):
        clock = FakeClock()
        game = _MemoryGame(resources(count), duration, rng=random.Random(4),
                           clock=clock.monotonic, sleep=clock.sleep)
        return game, clock

    def test_memory_solver_uses_revealed_cards_and_measured_actions(self):
        game, clock = self.game()
        reveals = []
        original_reveal = game.reveal

        def record(index):
            face = original_reveal(index)
            reveals.append((index, face))
            return face

        game.reveal = record
        progress = []
        result = _solve_game(game, lambda matched, total: progress.append((matched, total)))
        self.assertTrue(game.won)
        self.assertEqual(result["matched_pairs"], 6)
        self.assertEqual(result["usedSteps"], len(reveals) // 2)
        self.assertGreater(result["usedSteps"], 6)
        self.assertEqual(result["usedTimeMS"], int(clock.now) * 1000)
        self.assertGreaterEqual(result["usedTimeMS"], 1000)
        self.assertEqual(progress, [(3, 6)])
        paired = set()
        for first, second in zip(reveals[::2], reveals[1::2]):
            self.assertNotEqual(first[0], second[0])
            self.assertNotIn(first[0], paired)
            self.assertNotIn(second[0], paired)
            if first[1] == second[1]:
                paired.update((first[0], second[0]))
        self.assertEqual(len(paired), 12)

    def test_same_card_cannot_be_revealed_twice_in_a_pair(self):
        game, _ = self.game()
        game.reveal(0)
        with self.assertRaisesRegex(FlipGameError, "重复"):
            game.reveal(0)
        self.assertEqual(game.steps, 0)

    def test_timeout_never_creates_a_victory(self):
        game, _ = self.game(duration=1)
        with self.assertRaisesRegex(FlipGameError, "时限"):
            _solve_game(game, lambda *_: None)
        self.assertFalse(game.won)

    def test_card_id_distinguishes_identical_thumbnail_images(self):
        cards = resources(3)
        for card in cards:
            card["thumbnailImgLink"] = "https://images.invalid/same-thumbnail.jpg"
        clock = FakeClock()
        game = _MemoryGame(cards, 60, rng=random.Random(3),
                           clock=clock.monotonic, sleep=clock.sleep)
        result = _solve_game(game, lambda *_: None)
        self.assertEqual(result["matched_pairs"], 3)
        self.assertGreater(result["usedSteps"], 3)

    def test_missing_resources_and_invalid_session_duration_are_rejected(self):
        for cards, duration in (([], 60), (resources(101), 60), ([{}], 60),
                                (resources(), 0), (resources(), True),
                                (resources(), 301), (resources(), "invalid")):
            with self.subTest(cards=cards, duration=duration), self.assertRaises(FlipGameError):
                _MemoryGame(cards, duration)

    def test_larger_server_resource_pool_is_shuffled_then_limited_to_easy_pairs(self):
        clock = FakeClock()
        game = _MemoryGame(resources(10), 60, rng=random.Random(4),
                           clock=clock.monotonic, sleep=clock.sleep)
        self.assertEqual((game.total_pairs, game.size), (6, 12))
        result = _solve_game(game, lambda *_: None)
        self.assertEqual(result["matched_pairs"], 6)


class FreeFlipTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.clock_patch = patch("modules.qq_tasks.flip_games.time.monotonic", self.clock.monotonic)
        self.sleep_patch = patch("modules.qq_tasks.flip_games.time.sleep", self.clock.sleep)
        self.random_patch = patch("modules.qq_tasks.flip_games.random.SystemRandom",
                                  side_effect=lambda: random.Random(4))
        self.clock_patch.start()
        self.sleep_patch.start()
        self.random_patch.start()
        self.addCleanup(self.clock_patch.stop)
        self.addCleanup(self.sleep_patch.stop)
        self.addCleanup(self.random_patch.stop)

    def client(self, states, *, start_code=0, progress_code=0, finish_code=0,
               start_data=None, finish_exception=None):
        client = Mock()
        pending = iter(deepcopy(states))
        started = 0

        def call(module, method, param):
            nonlocal started
            self.assertEqual(module, "music.singercard.gamesvr")
            if method == "GetFlipGameConfig":
                return 0, next(pending)
            if method == "StartFlipGame":
                started += 1
                return start_code, deepcopy(start_data) if start_data is not None else {
                    "gameID": f"game-{started}", "totalTimeSec": 60,
                    "cardResources": resources()}
            if method == "ReportFlipGameProgress":
                return progress_code, {}
            if method == "FinishFlipGame":
                if finish_exception:
                    raise finish_exception
                return finish_code, {"debrisRewardFinal": 14, "settleLevel": 1}
            self.fail("Unexpected HTTP method: " + method)

        client._medal_call.side_effect = call
        return client

    def methods(self, client):
        return [call.args[1] for call in client._medal_call.call_args_list]

    def test_http_games_are_bounded_by_available_free_attempts(self):
        client = self.client([state(1, 14, 2), state(2, 28, 1), state(3, 42, 0)])
        result = play_free_flip_games(client, "974436", "singermedal")
        self.assertEqual(result["played"], 2)
        self.assertEqual(result["earned"], 28)
        self.assertEqual(result["remaining"], 0)
        self.assertTrue(result["verified"])
        self.assertEqual(self.methods(client), ["GetFlipGameConfig", "StartFlipGame",
                         "ReportFlipGameProgress", "FinishFlipGame", "GetFlipGameConfig",
                         "StartFlipGame", "ReportFlipGameProgress", "FinishFlipGame",
                         "GetFlipGameConfig"])
        client._open_task_page.assert_not_called()
        finishes = [call.args[2] for call in client._medal_call.call_args_list
                    if call.args[1] == "FinishFlipGame"]
        self.assertTrue(all(item["usedSteps"] > 6 for item in finishes))
        self.assertTrue(all(item["usedTimeMS"] >= 1000 for item in finishes))
        reports = [call.args[2] for call in client._medal_call.call_args_list
                   if call.args[1] == "ReportFlipGameProgress"]
        self.assertTrue(all(item["matchedPairNum"] == 3 and item["progressPercent"] == 50
                            for item in reports))

    def test_existing_ad_grants_do_not_expand_free_limit(self):
        client = self.client([state(3, 42, 3)])
        result = play_free_flip_games(client, "974436", "singermedal")
        self.assertEqual(result["played"], 0)
        self.assertTrue(result["already"])
        self.assertEqual(self.methods(client), ["GetFlipGameConfig"])
        client._open_task_page.assert_not_called()

    def test_card_business_uses_its_own_issue_and_reward(self):
        client = self.client([state(), state(1, 2, 2)])
        result = play_free_flip_games(client, "974419-1", "medalcard", 1)
        self.assertEqual(result["earned"], 2)
        self.assertTrue(all(call.args[2]["issue"] == "974419-1"
                            and call.args[2]["biz"] == "medalcard"
                            for call in client._medal_call.call_args_list))

    def test_unchanged_reward_or_counters_never_restarts(self):
        for after in (state(), state(1, 0, 2), state(0, 2, 2)):
            with self.subTest(after=after):
                client = self.client([state(), after])
                with self.assertRaisesRegex(FlipGameError, "不重复开始"):
                    play_free_flip_games(client, "974419-1", "medalcard")
                self.assertEqual(self.methods(client).count("StartFlipGame"), 1)

    def test_failed_finish_never_retries_or_starts_another_game(self):
        for settings in ({"finish_code": 9},
                         {"finish_exception": RuntimeError("private session details")}):
            with self.subTest(settings=settings):
                client = self.client([state()], **settings)
                with self.assertRaises(FlipGameError) as error:
                    play_free_flip_games(client, "974419-1", "medalcard")
                self.assertNotIn("private session", str(error.exception))
                self.assertEqual(self.methods(client).count("StartFlipGame"), 1)
                self.assertEqual(self.methods(client).count("FinishFlipGame"), 1)

    def test_rejected_progress_does_not_submit_victory(self):
        client = self.client([state()], progress_code=9)
        with self.assertRaises(FlipGameError):
            play_free_flip_games(client, "974419-1", "medalcard")
        self.assertEqual(self.methods(client).count("ReportFlipGameProgress"), 1)
        self.assertNotIn("FinishFlipGame", self.methods(client))

    def test_failed_start_and_incomplete_board_never_finish(self):
        for settings in ({"start_code": 9}, {"start_data": {}},
                         {"start_data": {"gameID": "valid", "totalTimeSec": 60,
                                         "cardResources": []}}):
            with self.subTest(settings=settings):
                client = self.client([state()], **settings)
                with self.assertRaises(FlipGameError):
                    play_free_flip_games(client, "974419-1", "medalcard")
                self.assertEqual(self.methods(client).count("StartFlipGame"), 1)
                self.assertNotIn("FinishFlipGame", self.methods(client))

    def test_failed_readback_does_not_start_another_game(self):
        client = self.client([state()])
        with self.assertRaises(FlipGameError):
            play_free_flip_games(client, "974419-1", "medalcard")
        self.assertEqual(self.methods(client).count("StartFlipGame"), 1)

    def test_incomplete_free_metadata_never_starts(self):
        invalid = state()
        del invalid["userState"]["todayFreePlayUsed"]
        unavailable_easy = state()
        unavailable_easy["config"]["difficulties"] = [{"difficulty": 3}]
        for value in (invalid, unavailable_easy, state(globalTodayRemainCount=0)):
            client = self.client([value])
            if value is invalid or value is unavailable_easy:
                with self.assertRaises(FlipGameError):
                    play_free_flip_games(client, "974419-1", "medalcard")
            else:
                self.assertEqual(play_free_flip_games(client, "974419-1", "medalcard")["played"], 0)
            self.assertNotIn("StartFlipGame", self.methods(client))

    def test_invalid_business_issue_or_limit_never_reads_account(self):
        for issue, biz, limit in (("974436", "medalcard", 3),
                                  ("974419-1", "singermedal", 3),
                                  ("../x", "medalcard", 1),
                                  ("974419-1", "medalcard", 4),
                                  ("974419-1", "medalcard", True),
                                  ("974419-1", [], 1)):
            client = self.client([])
            with self.assertRaises(FlipGameError):
                play_free_flip_games(client, issue, biz, limit)
            client._medal_call.assert_not_called()

    def test_task_view_exposes_actual_sessions_without_inventing_completion(self):
        task = {"TaskID": 1, "TaskType": "mini_game_singer", "Status": 0,
                "AchievedTimes": 0, "TotalTimes": 1,
                "BtnJumpURL": "https://y.qq.com/m/client/starlight_game/index.html?biz=singermedal&issue=974436",
                "ExtInfoStr": '{"PlayedCount":3,"TotalPlayCount":6}'}
        view = core._task_view(task)
        self.assertEqual((view["finish"], view["need"]), (3, 6))
        self.assertFalse(view["done"])

    def test_pool_games_require_free_mode_and_card_signin_alone_stays_independent(self):
        for enabled in (False, True):
            client = Mock()
            client.card_pool_signin.return_value = {"ok": True, "already": True}
            client.complete_card_pool_visits.return_value = {"ok": True, "done": 0, "pending": 0}
            client.match_card_challenge.return_value = {"ok": True, "played": 0}
            client.flip_card_challenge.return_value = {"ok": True, "played": 3, "earned": 6}
            with (patch.object(core, "MusicClient", return_value=client), patch.object(core.time, "sleep"),
                  patch('modules.qq_tasks.blind_box.claim_free_card_box',
                        return_value={'ok': True, 'msg': 'zero tickets'}),
                  patch('modules.qq_tasks.card_collect.claim_available',
                        return_value={'ok': True, 'claimed': [], 'pending': 0, 'msg': 'empty'}) as collect,
                  patch('modules.qq_tasks.free_status.card_pool_status', return_value={
                      'free_done': 0, 'free_total': 0, 'free_remaining': 0, 'verified': True,
                      'tasks': [], 'errors': [], 'collect': {}})):
                result = core.Task()._run_card_pools("offline", ["123-1"], play_free_games=enabled)
            self.assertEqual(client.flip_card_challenge.call_count, int(enabled))
            self.assertEqual(collect.call_count, int(enabled))
            self.assertEqual(result['fail'], 0)
            self.assertEqual(result["done"], int(enabled))


if __name__ == "__main__":
    unittest.main()
