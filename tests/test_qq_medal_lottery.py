"""乐迷抽抽乐：只用已有球、逐次核对剩余数量，幸运/超会两个奖池都要处理。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import medal_lottery as lot


class FakeClient:
    """按调用顺序返回奖池余量；DrawLottery 后自动把对应池减一。"""

    def __init__(self, tickets, draw_codes=None, freeze=None):
        # tickets: [(normal, super), ...]，第一个是初始状态
        self.tickets = list(tickets)
        self.draw_codes = list(draw_codes or [])
        self.freeze = freeze
        self.calls = []
        self.drawn = []

    def _state(self):
        return self.tickets[0] if len(self.tickets) == 1 else self.tickets.pop(0)

    def _medal_call(self, module, method, param):
        self.calls.append((method, dict(param)))
        if method == "GetLotteryTicket":
            normal, sup = self._state()
            if self.freeze:
                normal, sup = self.freeze
            return 0, {"NormalTicket": {"PlayID": "PR-Lottery-N", "Cnt": normal},
                       "SuperTicket": {"PlayID": "PR-Lottery-S", "Cnt": sup}}
        if method == "GenerateBillNo":
            return 0, {"BillNo": f"mlm_{len(self.drawn) + 1}"}
        if method == "DrawLottery":
            self.drawn.append(param["PlayID"])
            if self.draw_codes:
                code = self.draw_codes.pop(0)
                if code != 0:
                    return code, None
            return 0, {"LeftTicketNum": 0, "PrizeList": [{"Desc": "乐迷值+5"}]}
        raise AssertionError(method)


class LotteryTests(unittest.TestCase):
    def setUp(self):
        patch.object(lot.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def test_no_ball_does_not_generate_or_draw(self):
        client = FakeClient([(0, 0)])
        result = lot.play_free_lottery(client, "1")
        self.assertEqual(result["played"], 0)
        self.assertEqual([c[0] for c in client.calls], ["GetLotteryTicket"])

    def test_draws_normal_pool_until_empty(self):
        client = FakeClient([(2, 0), (1, 0), (0, 0), (0, 0)])
        result = lot.play_free_lottery(client, "1")
        self.assertEqual(result["normal_played"], 2)
        self.assertEqual(result["super_played"], 0)
        self.assertEqual(client.drawn, ["PR-Lottery-N", "PR-Lottery-N"])

    def test_draws_super_pool_too(self):
        client = FakeClient([(1, 1), (0, 1), (0, 0), (0, 0)])
        result = lot.play_free_lottery(client, "1")
        self.assertEqual(result["normal_played"], 1)
        self.assertEqual(result["super_played"], 1)
        self.assertEqual(client.drawn, ["PR-Lottery-N", "PR-Lottery-S"])
        self.assertEqual(len(result["prizes"]), 2)

    def test_super_only(self):
        client = FakeClient([(0, 2), (0, 1), (0, 0), (0, 0)])
        result = lot.play_free_lottery(client, "1")
        self.assertEqual(result["normal_played"], 0)
        self.assertEqual(result["super_played"], 2)
        self.assertEqual(client.drawn, ["PR-Lottery-S", "PR-Lottery-S"])

    def test_bill_failure_stops_before_draw(self):
        client = FakeClient([(2, 0)])
        client._medal_call = _fail_bill(client._medal_call)
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")
        self.assertEqual(client.drawn, [])

    def test_ball_count_not_decreasing_stops(self):
        client = FakeClient([(2, 0)], freeze=(2, 0))
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")
        self.assertEqual(len(client.drawn), 1)

    def test_super_bonus_from_progress_is_reported_not_error(self):
        client = FakeClient([(1, 0), (0, 0), (0, 1), (0, 0)])
        result = lot.play_free_lottery(client, "1")
        self.assertEqual(result["normal_played"], 1)
        self.assertEqual(result["super_played"], 1)
        self.assertEqual(result["bonus_super"], 1)
        self.assertEqual(client.drawn, ["PR-Lottery-N", "PR-Lottery-S"])
        self.assertIn("另赠超会球", result["msg"])

    def test_bonus_is_added_to_existing_super_balls_before_drawing(self):
        client = FakeClient([(1, 1), (0, 2), (0, 1), (0, 0)])
        result = lot.play_free_lottery(client, "1")
        self.assertEqual((result["played"], result["super_played"], result["bonus_super"]), (3, 2, 1))
        self.assertEqual(result["after"]["super"], 0)

    def test_new_balls_respect_total_per_pool_limit(self):
        client = FakeClient([(1, 1), (0, 3), (0, 2)])
        result = lot.play_free_lottery(client, "1", max_draws=1)
        self.assertTrue(result["limited"])
        self.assertEqual(result["bonus_super"], 2)
        self.assertEqual(result["played"], 2)
        self.assertEqual(result["after"]["super"], 2)

    def test_other_pool_decrease_is_not_treated_as_a_bonus(self):
        client = FakeClient([(1, 2), (0, 1)])
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")
        self.assertEqual(client.drawn, ["PR-Lottery-N"])

    def test_activity_change_stops_before_the_next_draw(self):
        client = FakeClient([(2, 0), (1, 0)])
        original = client._medal_call
        def call(module, method, param):
            code, data = original(module, method, param)
            if method == "GetLotteryTicket" and client.drawn:
                data["NormalTicket"]["PlayID"] = "PR-Lottery-OTHER"
            return code, data
        client._medal_call = call
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")
        self.assertEqual(len(client.drawn), 1)

    def test_repeated_bill_is_never_submitted_twice(self):
        client = FakeClient([(2, 0), (1, 0)])
        original = client._medal_call
        def call(module, method, param):
            if method == "GenerateBillNo":
                return 0, {"BillNo": "same_bill"}
            return original(module, method, param)
        client._medal_call = call
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")
        self.assertEqual(len(client.drawn), 1)

    def test_missing_balances_do_not_mean_zero_free_balls(self):
        client = FakeClient([(1, 0)])
        client._medal_call = lambda *_: (0, {"NormalTicket": {}, "SuperTicket": {}})
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")

    def test_lost_draw_response_still_reads_balance_once_without_replay(self):
        client = FakeClient([(2, 0), (1, 0)])
        original = client._medal_call
        def call(module, method, param):
            if method == "DrawLottery":
                client.drawn.append(param["PlayID"])
                raise TimeoutError("private token in original error")
            return original(module, method, param)
        client._medal_call = call
        with self.assertRaises(lot.LotteryError) as raised:
            lot.play_free_lottery(client, "1")
        self.assertTrue(raised.exception.changed)
        self.assertEqual(raised.exception.readback, {"normal": 1, "super": 0})
        self.assertNotIn("private token", str(raised.exception))
        self.assertEqual(len(client.drawn), 1)
        self.assertEqual([name for name, _ in client.calls].count("GetLotteryTicket"), 2)

    def test_numeric_boolean_code_never_counts_as_a_success(self):
        client = FakeClient([(1, 0)])
        client._medal_call = lambda *_: (False, {"NormalTicket": {"PlayID": "N", "Cnt": 1},
                                                "SuperTicket": {"PlayID": "S", "Cnt": 0}})
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")
        self.assertEqual(client.drawn, [])

    def test_idle_read_failure_preserves_confirmed_draw_and_last_balance(self):
        client = FakeClient([(1, 0), (0, 0)])
        original = client._medal_call
        def call(module, method, param):
            if method == "GetLotteryTicket" and len(client.calls) == 4:
                raise TimeoutError("private transport details")
            return original(module, method, param)
        client._medal_call = call
        with self.assertRaises(lot.LotteryError) as raised:
            lot.play_free_lottery(client, "1")
        self.assertTrue(raised.exception.changed)
        self.assertEqual(raised.exception.readback, {"normal": 0, "super": 0})
        self.assertEqual(len(client.drawn), 1)
        self.assertNotIn("private", str(raised.exception))

    def test_next_bill_failure_preserves_previous_draw(self):
        for transport_error in (True, False):
            with self.subTest(transport_error=transport_error):
                client = FakeClient([(2, 0), (1, 0)])
                original = client._medal_call
                def call(module, method, param):
                    if method == "GenerateBillNo" and client.drawn:
                        if transport_error:
                            raise TimeoutError("private transport details")
                        return 1, {}
                    return original(module, method, param)
                client._medal_call = call
                with self.assertRaises(lot.LotteryError) as raised:
                    lot.play_free_lottery(client, "1")
                self.assertTrue(raised.exception.changed)
                self.assertEqual(raised.exception.readback, {"normal": 1, "super": 0})
                self.assertEqual(len(client.drawn), 1)
                self.assertNotIn("private", str(raised.exception))

    def test_malformed_optional_prize_list_does_not_lose_balance_verification(self):
        client = FakeClient([(1, 0), (0, 0)])
        original = client._medal_call
        def call(module, method, param):
            code, data = original(module, method, param)
            if method == "DrawLottery":
                data["PrizeList"] = 1
            return code, data
        client._medal_call = call
        result = lot.play_free_lottery(client, "1")
        self.assertEqual(result["played"], 1)
        self.assertEqual(result["prizes"], [])

    def test_draw_rejected_is_not_retried(self):
        client = FakeClient([(2, 0)], draw_codes=[100210])
        with self.assertRaises(lot.LotteryError):
            lot.play_free_lottery(client, "1")
        self.assertEqual(len(client.drawn), 1)


def _fail_bill(inner):
    def wrapper(module, method, param):
        if method == "GenerateBillNo":
            return 10000, {"BillNo": ""}
        return inner(module, method, param)
    return wrapper


if __name__ == "__main__":
    unittest.main()
