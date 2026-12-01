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
            return 0, {"BillNo": "mlm_1"}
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
        client = FakeClient([(1, 0), (0, 0), (0, 1)])
        result = lot.play_free_lottery(client, "1")
        self.assertEqual(result["normal_played"], 1)
        self.assertEqual(result["bonus_super"], 1)
        self.assertIn("另赠超会球", result["msg"])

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
