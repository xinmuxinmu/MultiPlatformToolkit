"""荣誉榜抢红包：只抢明确可抢的，次数与结果都要服务端确认。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import red_pack as rp


def pack(pack_id, status=rp.STATUS_CAN_GRAB, nick="乐迷"):
    return {"ID": pack_id, "Status": status, "Nick": nick, "Name": "红包"}


class FakeClient:
    def __init__(self, left, lists, grabs=None):
        self.left = left
        self.lists = list(lists)
        self.grabs = list(grabs or [])
        self.calls = []

    def _medal_call(self, module, method, param):
        self.calls.append((method, dict(param)))
        if method == "GetRedPackEntryStatus":
            return 0, {"LeftGrabCnt": self.left, "PackNum": 1, "Status": 1}
        if method == "GetRedPackList":
            return 0, {"RedPackList": self.lists.pop(0) if self.lists else [],
                       "SingerPackList": []}
        if method == "GrabRedPack":
            if self.grabs:
                code, data = self.grabs.pop(0)
                if code == 0 and data.get("Result") == rp.RESULT_GRABBED:
                    self.left = data.get("LeftGrabCnt", max(0, self.left - 1))
                return code, data
            self.left = max(0, self.left - 1)
            return 0, {"Result": rp.RESULT_GRABBED, "FanValue": 5,
                       "LeftGrabCnt": self.left}
        raise AssertionError(method)


class RedPackTests(unittest.TestCase):
    def setUp(self):
        patch.object(rp.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def test_no_quota_does_not_list_or_grab(self):
        client = FakeClient(0, [])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(result["grabbed"], [])
        self.assertEqual([c[0] for c in client.calls], ["GetRedPackEntryStatus"])

    def test_grabs_only_can_grab_packs(self):
        client = FakeClient(2, [[pack("a"), pack("b", status=3)]])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(len(result["grabbed"]), 1)
        ids = [c[1]["RedPackID"] for c in client.calls if c[0] == "GrabRedPack"]
        self.assertEqual(ids, ["a"])

    def test_stops_when_server_says_nothing(self):
        client = FakeClient(2, [[pack("a")], [pack("b")]],
                            grabs=[(0, {"Result": rp.RESULT_NOTHING, "LeftGrabCnt": 2})])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(result["grabbed"], [])
        self.assertEqual(len([c for c in client.calls if c[0] == "GrabRedPack"]), 1)

    def test_quota_decrement_stops_loop(self):
        client = FakeClient(2, [[pack("a")], [pack("b")]],
                            grabs=[(0, {"Result": rp.RESULT_GRABBED, "FanValue": 3,
                                        "LeftGrabCnt": 0})])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(len(result["grabbed"]), 1)
        self.assertEqual(len([c for c in client.calls if c[0] == "GrabRedPack"]), 1)

    def test_business_error_is_not_retried(self):
        client = FakeClient(1, [[pack("a")]], grabs=[(30001, None)])
        with self.assertRaises(rp.RedPackError):
            rp.grab_red_packs(client, "1")
        self.assertEqual(len([c for c in client.calls if c[0] == "GrabRedPack"]), 1)


if __name__ == "__main__":
    unittest.main()
