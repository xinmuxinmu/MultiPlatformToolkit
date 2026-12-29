"""荣誉榜抢红包：只抢明确可抢的，次数与结果都要服务端确认。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import red_pack as rp


def pack(pack_id, status=rp.STATUS_CAN_GRAB, nick="乐迷"):
    return {"ID": pack_id, "Status": status, "Nick": nick, "Name": "红包",
            "Pos": f"position-{pack_id}"}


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
            page = self.lists.pop(0) if self.lists else []
            if isinstance(page, dict):
                return 0, page
            return 0, {"RedPackList": page, "SingerPackList": [],
                       "HasMore": bool(self.lists)}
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

    def test_nothing_result_does_not_hide_later_packet_or_retry_same_one(self):
        client = FakeClient(2, [[pack("a")], [pack("b")]],
                            grabs=[(0, {"Result": rp.RESULT_NOTHING, "LeftGrabCnt": 2})])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(len(result["grabbed"]), 1)
        self.assertEqual([c[1]["RedPackID"] for c in client.calls if c[0] == "GrabRedPack"], ["a", "b"])
        self.assertEqual(result["after"]["left"], 1)

    def test_quota_decrement_stops_loop(self):
        client = FakeClient(1, [[pack("a")], [pack("b")]],
                            grabs=[(0, {"Result": rp.RESULT_GRABBED, "FanValue": 3,
                                        "LeftGrabCnt": 0})])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(len(result["grabbed"]), 1)
        self.assertEqual(len([c for c in client.calls if c[0] == "GrabRedPack"]), 1)

    def test_missing_quota_is_unknown_instead_of_exhausted(self):
        client = FakeClient(None, [])
        with self.assertRaises(rp.RedPackError):
            rp.grab_red_packs(client, "1")
        self.assertEqual([c[0] for c in client.calls], ["GetRedPackEntryStatus"])

    def test_contradictory_decrement_is_not_counted_as_success(self):
        client = FakeClient(2, [[pack("a")]], grabs=[(0, {
            "Result": rp.RESULT_GRABBED, "FanValue": 3, "LeftGrabCnt": 0})])
        with self.assertRaises(rp.RedPackError) as error:
            rp.grab_red_packs(client, "1")
        self.assertEqual(error.exception.partial["grabbed"], [])
        self.assertEqual(error.exception.partial["after"]["left"], 0)

    def test_partial_success_survives_later_rejection(self):
        client = FakeClient(2, [[pack("a")], [pack("b")]], grabs=[
            (0, {"Result": rp.RESULT_GRABBED, "FanValue": 3, "LeftGrabCnt": 1}),
            (30001, None)])
        with self.assertRaises(rp.RedPackError) as error:
            rp.grab_red_packs(client, "1")
        self.assertEqual(len(error.exception.partial["grabbed"]), 1)
        self.assertEqual(error.exception.partial["earned"], 3)
        self.assertEqual(error.exception.partial["attempted"], 2)
        self.assertFalse(error.exception.partial["reward_verified"])

    def test_success_response_without_independent_decrement_stops(self):
        class StaleQuota(FakeClient):
            def _medal_call(self, module, method, params):
                result = super()._medal_call(module, method, params)
                if method == "GrabRedPack":
                    self.left = 2
                return result
        client = StaleQuota(2, [[pack("a")]])
        with self.assertRaises(rp.RedPackError) as error:
            rp.grab_red_packs(client, "1")
        self.assertEqual(error.exception.partial["grabbed"], [])
        self.assertEqual(error.exception.partial["after"]["left"], 2)

    def test_readback_failure_preserves_prior_confirmed_grab(self):
        class FailedRead(FakeClient):
            reads = 0
            def _medal_call(self, module, method, params):
                if method == "GetRedPackEntryStatus":
                    self.reads += 1
                    if self.reads == 3:
                        raise TimeoutError("PRIVATE-URL")
                return super()._medal_call(module, method, params)
        client = FailedRead(2, [[pack("a")], [pack("b")]])
        with self.assertRaises(rp.RedPackError) as error:
            rp.grab_red_packs(client, "1")
        self.assertEqual(len(error.exception.partial["grabbed"]), 1)
        self.assertEqual(error.exception.partial["after"]["left"], 1)
        self.assertNotIn("PRIVATE", str(error.exception))

    def test_core_retains_partial_grabs_in_summary(self):
        from modules.qq_tasks import core
        task = core.Task()
        partial = {"grabbed": ["已确认红包"], "earned": 3, "changed": True}
        with (patch.object(core, "MusicClient"),
              patch.object(rp, "grab_red_packs", side_effect=rp.RedPackError("stopped", partial=partial))):
            result = task._run_redpack("offline", ["1"])
        self.assertEqual((result["grabbed"], result["done"], result["fail"]), (1, 1, 1))
        self.assertTrue(result["rows"][0]["changed"])

    def test_business_error_is_not_retried(self):
        client = FakeClient(1, [[pack("a")]], grabs=[(30001, None)])
        with self.assertRaises(rp.RedPackError):
            rp.grab_red_packs(client, "1")
        self.assertEqual(len([c for c in client.calls if c[0] == "GrabRedPack"]), 1)

    def test_first_page_and_older_cursor_match_official_flow(self):
        client = FakeClient(1, [[pack("a", status=3), pack("b", status=3)], [pack("c")]])
        result = rp.grab_red_packs(client, "1")
        calls = [c[1] for c in client.calls if c[0] == "GetRedPackList"]
        self.assertEqual(calls, [
            {"MedalID": "1", "PageSize": 6, "Direction": 2, "IsFirst": True, "LastPos": ""},
            {"MedalID": "1", "PageSize": 6, "Direction": 2, "LastPos": "position-a"}])
        self.assertEqual(len(result["grabbed"]), 1)
        self.assertEqual(result["pages_read"], 2)
        self.assertNotIn("position-", str(result))

    def test_normal_and_singer_packets_are_deduplicated(self):
        client = FakeClient(3, [{"RedPackList": [pack("a"), pack("b")],
                                 "SingerPackList": [pack("a"), pack("c")], "HasMore": False}])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(len(result["grabbed"]), 3)
        self.assertEqual(result["pages_read"], 1)
        self.assertEqual([c[1]["RedPackID"] for c in client.calls if c[0] == "GrabRedPack"], ["a", "b", "c"])

    def test_singer_position_cannot_replace_ordinary_first_cursor(self):
        client = FakeClient(1, [
            {"RedPackList": [pack("ordinary", status=3)],
             "SingerPackList": [pack("singer", status=3)], "HasMore": True}, [pack("target")]])
        rp.grab_red_packs(client, "1")
        calls = [c[1] for c in client.calls if c[0] == "GetRedPackList"]
        self.assertEqual(calls[1]["LastPos"], "position-ordinary")

    def test_default_continues_beyond_five_confirmed_grabs(self):
        client = FakeClient(7, [[pack(str(i)) for i in range(7)]])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual((len(result["grabbed"]), result["after"]["left"]), (7, 0))
        self.assertFalse(result["limit_reached"])

    def test_explicit_submission_limit_is_preserved_and_disclosed(self):
        client = FakeClient(7, [[pack(str(i)) for i in range(7)]])
        result = rp.grab_red_packs(client, "1", max_grabs=2)
        self.assertEqual((len(result["grabbed"]), result["after"]["left"]), (2, 5))
        self.assertTrue(result["limit_reached"])
        self.assertIn("5 次未处理", result["msg"])
        self.assertFalse(result["list_exhausted"])

    def test_zero_limit_does_not_read_list_or_claim_exhaustion(self):
        client = FakeClient(1, [[pack("a")]])
        result = rp.grab_red_packs(client, "1", max_grabs=0)
        self.assertTrue(result["limit_reached"])
        self.assertFalse(result["list_exhausted"])
        self.assertEqual([c[0] for c in client.calls], ["GetRedPackEntryStatus"])

    def test_invalid_explicit_limit_does_not_send_requests(self):
        for limit in (-1, True, "2", 1.5):
            with self.subTest(limit=limit):
                client = FakeClient(1, [])
                with self.assertRaises(rp.RedPackError):
                    rp.grab_red_packs(client, "1", max_grabs=limit)
                self.assertEqual(client.calls, [])

    def test_missing_more_marker_remains_unknown_after_confirmed_grab(self):
        for more in (None, 0, "false"):
            with self.subTest(more=more):
                client = FakeClient(2, [{"RedPackList": [pack("a")],
                                         "SingerPackList": [], "HasMore": more}])
                with self.assertRaises(rp.RedPackError) as error:
                    rp.grab_red_packs(client, "1")
                self.assertEqual(len(error.exception.partial["grabbed"]), 1)
                self.assertEqual(error.exception.partial["after"]["left"], 1)
                self.assertFalse(error.exception.partial["list_exhausted"])

    def test_missing_and_looping_cursors_stop_without_replaying(self):
        for first, second in (({"RedPackList": [], "HasMore": True}, []),
                              ([pack("a", status=3)], [pack("a", status=3)])):
            with self.subTest(first=first):
                pages = [first] if not second else [first, {"RedPackList": second, "HasMore": True}]
                client = FakeClient(1, pages)
                with self.assertRaises(rp.RedPackError) as error:
                    rp.grab_red_packs(client, "1")
                self.assertEqual(error.exception.partial["attempted"], 0)
                self.assertNotIn("position-", str(error.exception))
                self.assertFalse(error.exception.partial["list_exhausted"])

    def test_packet_repeated_across_pages_is_submitted_once(self):
        client = FakeClient(3, [[pack("a")], [pack("a"), pack("b")]])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(result["attempted"], 2)
        self.assertTrue(result["list_exhausted"])
        self.assertEqual(result["after"]["left"], 1)

    def test_invalid_list_and_conflicting_duplicates_are_unknown(self):
        for data in ({}, {"RedPackList": "bad"}, {"RedPackList": [None]},
                     {"RedPackList": [pack("a"), pack("a", status=3)]},
                     {"RedPackList": [pack("INVALID-URL")]},
                     {"RedPackList": [pack("a", status=True)]}):
            with self.subTest(data=data):
                client = FakeClient(1, [data])
                with self.assertRaises(rp.RedPackError) as error:
                    rp.grab_red_packs(client, "1")
                self.assertEqual(error.exception.partial["attempted"], 0)

    def test_live_null_singer_list_and_empty_normal_list_are_supported(self):
        client = FakeClient(1, [{"RedPackList": [pack("a")],
                                 "SingerPackList": None, "HasMore": False}])
        result = rp.grab_red_packs(client, "1")
        self.assertEqual(len(result["grabbed"]), 1)
        client = FakeClient(1, [{"RedPackList": None, "SingerPackList": None, "HasMore": False}])
        result = rp.grab_red_packs(client, "1")
        self.assertTrue(result["list_exhausted"])
        self.assertEqual(result["attempted"], 0)


if __name__ == "__main__":
    unittest.main()
