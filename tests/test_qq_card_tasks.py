"""Offline lyric-card page task tests; never load credentials or use a network."""
from copy import deepcopy
from email.message import Message
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.request
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import card_tasks as card
from modules.qq_tasks import http_tasks


POOL = "974419-1"
VISIT = {"ok": True, "status": 200, "transport": "http"}
URL = "https://y.qq.com/m/annual_poem/index.html?entry=server&proof=PRIVATE-URL"


def task(**updates):
    value = {"TaskID": 17, "UniqueID": "PRIVATE-UNIQUE", "TaskType": 6,
             "TotalTimes": 1, "AchievedTimes": 0, "ExtInfoStr": "PRIVATE-PROOF",
             "Btn": {"Scheme": URL, "ContentType": "", "Content": ""}}
    value.update(updates)
    return value


class FakeClient:
    cookie = "uin=offline; qqmusic_key=PRIVATE-COOKIE; pgv_pvid=123"

    def __init__(self, rows=None):
        self.rows = [task()] if rows is None else deepcopy(rows)
        self.home = {"SVipPoolInfo": {"SVipPool": False, "SinglePrice": 0, "TenPrice": 0},
                     "StatusInfo": {"Status": 0}, "RemainDraws": 28}
        self.svip = False
        self.calls = []
        self.fail = ""
        self.report_code = 0
        self.confirm = True
        self.after_rows = None
        self.list_reads = 0
        self.home_reads = 0

    def _medal_call(self, module, method, param):
        self.calls.append((module, method, deepcopy(param)))
        if method == "GetCardHomepage":
            self.home_reads += 1
            if self.fail == "home" or (self.fail == "home_after" and self.home_reads > 1):
                raise RuntimeError("PRIVATE-COOKIE PRIVATE-PROOF PRIVATE-URL")
            return 0, deepcopy(self.home)
        if method == "GetTaskList":
            self.list_reads += 1
            if self.fail == "tasks" or (self.fail == "readback" and self.list_reads > 1):
                raise RuntimeError("PRIVATE-COOKIE PRIVATE-PROOF PRIVATE-URL")
            rows = self.after_rows if self.list_reads > 1 and self.after_rows is not None else self.rows
            return 0, {"Svip": self.svip, "TaskList": deepcopy(rows)}
        if method == "CgiTaskReport":
            if self.confirm:
                for row in self.rows:
                    if row.get("ExtInfoStr") == param.get("ExtInfoStr"):
                        row["AchievedTimes"] = 1
                        self.home["RemainDraws"] += 1
            if self.fail == "report":
                raise RuntimeError("PRIVATE-COOKIE PRIVATE-PROOF PRIVATE-URL")
            return self.report_code, {}
        raise AssertionError(method)

    def reports(self):
        return [c for c in self.calls if c[1] == "CgiTaskReport"]


class CardVisitTests(unittest.TestCase):
    def run_task(self, client):
        with patch.object(card, "visit_task_url", return_value=VISIT) as visit:
            result = card.complete_free_card_visits(client, POOL)
        return result, visit

    def test_actual_visit_then_one_exact_report_and_independent_reads(self):
        client = FakeClient()
        events = []
        call = client._medal_call
        def rpc(module, method, param):
            events.append(method)
            return call(module, method, param)
        client._medal_call = rpc
        with patch.object(card, "visit_task_url", side_effect=lambda *args, **kwargs:
                          events.append("visit") or VISIT) as visit:
            result = card.complete_free_card_visits(client, POOL)
        self.assertEqual(events, ["GetCardHomepage", "GetTaskList", "visit",
                                  "CgiTaskReport", "GetTaskList", "GetCardHomepage"])
        self.assertEqual(client.reports(), [(card._TASK_MODULE, "CgiTaskReport", {
            "GroupKeyType": 1, "GroupKey": POOL, "ExtInfoStr": "PRIVATE-PROOF"})])
        self.assertEqual(client.calls[1], (card._TASK_MODULE, "GetTaskList", {
            "GroupKeyType": 1, "GroupKey": POOL, "From": 1}))
        self.assertEqual(visit.call_args.args[0], URL)
        self.assertEqual(visit.call_args.args[1]["qqmusic_key"], "PRIVATE-COOKIE")
        self.assertEqual((result["attempted"], result["visited"], result["done"], result["pending"]),
                         (1, 1, 1, 0))
        self.assertEqual((result["balance_before"], result["balance_after"]), (28, 29))
        self.assertTrue(result["verified"])
        self.assertTrue(result["changed"])
        self.assertNotIn("PRIVATE", repr(result))
        self.assertTrue(all(c[1] in ("GetCardHomepage", "GetTaskList", "CgiTaskReport")
                            for c in client.calls))

    def test_invalid_pool_never_reads_or_writes(self):
        for pool in (None, 1, "", "bad-pool", "974419/1", "974419-0", "0-1", POOL + "\n"):
            client = FakeClient()
            with self.subTest(pool=pool), self.assertRaises(card.CardTaskError):
                card.complete_free_card_visits(client, pool)
            self.assertEqual(client.calls, [])

    def test_paid_closed_or_unknown_pool_does_not_read_tasks_or_visit(self):
        variants = [
            {"SVipPoolInfo": {}},
            {"SVipPoolInfo": {"SVipPool": True, "SinglePrice": 0, "TenPrice": 0}},
            {"SVipPoolInfo": {"SVipPool": False, "SinglePrice": 1, "TenPrice": 0}},
            {"SVipPoolInfo": {"SVipPool": False, "SinglePrice": 0, "TenPrice": 1}},
            {"SVipPoolInfo": {"SVipPool": False, "SinglePrice": False, "TenPrice": 0}},
            {"StatusInfo": {"Status": 1}}, {"StatusInfo": {}}, {"RemainDraws": None},
            {"RemainDraws": -1}]
        for variant in variants:
            client = FakeClient(); client.home.update(variant)
            with self.subTest(variant=variant), patch.object(card, "visit_task_url") as visit:
                with self.assertRaises(card.CardTaskError) as raised:
                    card.complete_free_card_visits(client, POOL)
            self.assertFalse(raised.exception.changed)
            self.assertEqual([c[1] for c in client.calls], ["GetCardHomepage"])
            visit.assert_not_called()

    def test_account_vip_is_not_confused_with_paid_pool(self):
        client = FakeClient(); client.svip = True
        result, _ = self.run_task(client)
        self.assertEqual(result["done"], 1)

    def test_only_strict_numeric_jump_type_and_one_unfinished_time(self):
        variants = ([{"TaskType": value} for value in
                     (True, "6", 6.0, 1, 2, 3, 4, 5, 7, 8, 9, 10,
                      "share_song", "share_medal")]
                    + [{"TotalTimes": value} for value in (True, "1", 1.0, 0, 2)]
                    + [{"AchievedTimes": value} for value in (None, False, "0", -1, 1)])
        for variant in variants:
            client = FakeClient([task(**variant)])
            with self.subTest(variant=variant):
                result, visit = self.run_task(client)
            self.assertEqual((result["attempted"], result["done"]), (0, 0))
            self.assertEqual(client.reports(), [])
            visit.assert_not_called()

    def test_missing_identity_or_proof_never_visits_or_reports(self):
        variants = ([{"TaskID": v} for v in (None, True, 0, "17")]
                    + [{"UniqueID": v} for v in (None, "", " ", "bad\nvalue")]
                    + [{"ExtInfoStr": v} for v in (None, "", " ", "x" * 8193)])
        for variant in variants:
            client = FakeClient([task(**variant)])
            with self.subTest(variant=variant):
                result, visit = self.run_task(client)
            self.assertEqual(result["attempted"], 0)
            visit.assert_not_called()

    def test_only_exact_official_annual_poem_target_is_allowed(self):
        urls = ("qqmusic://open?url=" + URL, "https://www.xiaohongshu.com/",
                URL.replace("y.qq.com", "y.qq.com.evil.example"),
                URL.replace("y.qq.com", "i.y.qq.com"), URL.replace("https:", "http:"),
                URL.replace("y.qq.com", "user:secret@y.qq.com"),
                URL.replace("y.qq.com", "y.qq.com:444"), URL + "#fragment",
                URL.replace("annual_poem", "another_page"), URL + "\n")
        for url in urls:
            client = FakeClient([task(Btn={"Scheme": url})])
            with self.subTest(url=url):
                result, visit = self.run_task(client)
            self.assertEqual(result["attempted"], 0)
            visit.assert_not_called()

    def test_unknown_initial_http_or_task_schema_never_writes_or_leaks(self):
        for mode in ("home", "tasks", "schema"):
            client = FakeClient(); client.fail = mode
            if mode == "schema":
                client.svip = None
            with self.subTest(mode=mode), patch.object(card, "visit_task_url") as visit:
                with self.assertRaises(card.CardTaskError) as raised:
                    card.complete_free_card_visits(client, POOL)
            self.assertFalse(raised.exception.changed)
            self.assertNotIn("PRIVATE", str(raised.exception))
            visit.assert_not_called()
            self.assertEqual(client.reports(), [])

    def test_duplicate_identity_or_proof_stops_before_visiting(self):
        for rows in ([task(), task()], [task(), task(TaskID=18, UniqueID="second")]):
            client = FakeClient(rows)
            with patch.object(card, "visit_task_url") as visit:
                with self.assertRaises(card.CardTaskError):
                    card.complete_free_card_visits(client, POOL)
            visit.assert_not_called()
            self.assertEqual(client.reports(), [])

    def test_visit_failure_does_not_report_or_echo_authenticated_url(self):
        client = FakeClient()
        with patch.object(card, "visit_task_url", side_effect=RuntimeError(URL + " PRIVATE-COOKIE")):
            result = card.complete_free_card_visits(client, POOL)
        self.assertEqual((result["attempted"], result["done"]), (0, 0))
        self.assertFalse(result["changed"])
        self.assertFalse(result["verified"])
        self.assertNotIn("PRIVATE", repr(result))
        self.assertEqual(client.reports(), [])

    def test_updated_task_cannot_reuse_previously_submitted_proof(self):
        second = task(TaskID=18, UniqueID="second", ExtInfoStr="second-proof")
        client = FakeClient([task(), second])
        client.after_rows = [task(AchievedTimes=1),
                             task(TaskID=18, UniqueID="second")]
        result, visit = self.run_task(client)
        self.assertEqual((result["attempted"], result["done"], result["pending"]), (1, 1, 0))
        self.assertEqual(len(client.reports()), 1)
        self.assertEqual(visit.call_count, 1)
        self.assertFalse(result["verified"])
        self.assertNotIn("PRIVATE", repr(result))

    def test_updated_unfinished_tasks_with_duplicate_proof_are_not_reported(self):
        client = FakeClient([task(), task(TaskID=18, UniqueID="second", ExtInfoStr="two"),
                             task(TaskID=19, UniqueID="third", ExtInfoStr="three")])
        client.after_rows = [task(AchievedTimes=1),
                             task(TaskID=18, UniqueID="second", ExtInfoStr="changed"),
                             task(TaskID=19, UniqueID="third", ExtInfoStr="changed")]
        result, visit = self.run_task(client)
        self.assertEqual((result["attempted"], result["done"]), (1, 1))
        self.assertEqual(len(client.reports()), 1)
        self.assertEqual(visit.call_count, 1)
        self.assertFalse(result["verified"])

    def test_success_response_without_progress_is_pending_and_never_repeated(self):
        client = FakeClient(); client.confirm = False
        result, visit = self.run_task(client)
        self.assertEqual((result["attempted"], result["done"], result["pending"]), (1, 0, 1))
        self.assertTrue(result["verified"])
        self.assertEqual(len(client.reports()), 1)
        self.assertEqual(visit.call_count, 1)

    def test_report_unknown_is_read_back_once_without_retry_or_next_task(self):
        second = task(TaskID=18, UniqueID="second", ExtInfoStr="second-proof")
        client = FakeClient([task(), second]); client.fail = "report"; client.confirm = False
        result, visit = self.run_task(client)
        self.assertEqual((result["attempted"], result["done"], result["pending"]), (1, 0, 1))
        self.assertEqual(client.list_reads, 2)
        self.assertEqual(len(client.reports()), 1)
        self.assertEqual(visit.call_count, 1)
        self.assertTrue(result["changed"])
        self.assertNotIn("PRIVATE", repr(result))

    def test_uncertain_report_may_only_count_real_server_confirmed_progress(self):
        client = FakeClient(); client.fail = "report"
        result, _ = self.run_task(client)
        self.assertEqual((result["done"], result["pending"]), (1, 0))
        self.assertTrue(result["verified"])
        self.assertEqual(len(client.reports()), 1)

    def test_rejected_report_does_not_retry_and_still_reads_progress(self):
        client = FakeClient(); client.report_code = 1; client.confirm = False
        result, _ = self.run_task(client)
        self.assertEqual((result["done"], result["pending"]), (0, 1))
        self.assertEqual(client.list_reads, 2)
        self.assertEqual(len(client.reports()), 1)

    def test_unconfirmed_or_mismatched_readback_never_counts_completion(self):
        for mode in ("network", "missing", "other_id", "other_unique", "other_type", "duplicate"):
            client = FakeClient()
            if mode == "network":
                client.fail = "readback"
            elif mode == "missing":
                client.after_rows = []
            else:
                updates = {"other_id": {"TaskID": 18}, "other_unique": {"UniqueID": "second"},
                           "other_type": {"TaskType": 3}, "duplicate": {}}[mode]
                row = task(AchievedTimes=1, **updates)
                client.after_rows = [row, deepcopy(row)] if mode == "duplicate" else [row]
            with self.subTest(mode=mode):
                result, _ = self.run_task(client)
            self.assertEqual((result["done"], result["pending"]), (0, 1))
            self.assertFalse(result["verified"])
            self.assertEqual(len(client.reports()), 1)
            self.assertNotIn("PRIVATE", repr(result))

    def test_balance_readback_failure_keeps_verified_task_count_and_no_new_report(self):
        client = FakeClient(); client.fail = "home_after"
        result, _ = self.run_task(client)
        self.assertEqual((result["done"], result["pending"]), (1, 0))
        self.assertIsNone(result["balance_after"])
        self.assertFalse(result["verified"])
        self.assertEqual(len(client.reports()), 1)

    def test_two_distinct_supported_tasks_are_reported_once_each(self):
        client = FakeClient([task(), task(TaskID=18, UniqueID="second", ExtInfoStr="second-proof")])
        result, visit = self.run_task(client)
        self.assertEqual((result["attempted"], result["done"], result["pending"]), (2, 2, 0))
        self.assertEqual(visit.call_count, 2)
        self.assertEqual(len(client.reports()), 2)
        self.assertEqual(result["balance_after"], 30)

    def test_real_visit_helper_blocks_external_redirect_before_any_report(self):
        class Redirect(urllib.request.BaseHandler):
            handler_order = 100
            def __init__(self):
                self.requests = []
            def https_open(self, request):
                self.requests.append(request)
                headers = Message(); headers["Location"] = "https://evil.example/PRIVATE-URL"
                response = addinfourl(io.BytesIO(b"redirect"), headers, request.full_url, 302)
                response.msg = "Redirect"
                return response
        client, transport = FakeClient(), Redirect()
        build = urllib.request.build_opener
        with patch.object(http_tasks.urllib.request, "build_opener",
                          side_effect=lambda *handlers: build(*handlers, transport)):
            result = card.complete_free_card_visits(client, POOL)
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(client.reports(), [])
        self.assertEqual(result["attempted"], 0)
        self.assertFalse(result["verified"])
        self.assertNotIn("PRIVATE", repr(result))

    def test_real_visit_helper_blocks_login_or_other_official_page_redirect(self):
        for target in ("https://y.qq.com/portal/profile.html",
                       "https://graph.qq.com/oauth2.0/show?client_id=offline",
                       "https://y.qq.com/m/login/index.html"):
            class Redirect(urllib.request.BaseHandler):
                handler_order = 100
                def __init__(self):
                    self.requests = []
                def https_open(self, request):
                    self.requests.append(request)
                    headers = Message()
                    code = 302 if request.full_url == URL else 200
                    if code == 302:
                        headers["Location"] = target
                    response = addinfourl(io.BytesIO(b"page"), headers, request.full_url, code)
                    response.msg = "Page"
                    return response
            client, transport = FakeClient(), Redirect()
            build = urllib.request.build_opener
            with self.subTest(target=target), patch.object(
                    http_tasks.urllib.request, "build_opener",
                    side_effect=lambda *handlers: build(*handlers, transport)):
                result = card.complete_free_card_visits(client, POOL)
            self.assertEqual(len(transport.requests), 1)
            self.assertEqual(client.reports(), [])
            self.assertEqual(result["attempted"], 0)
            self.assertFalse(result["verified"])
            self.assertNotIn("PRIVATE", repr(result))


def ad_task(**updates):
    value = {"TaskID": 2020260, "UniqueID": "AD-UNIQUE", "TaskType": 2,
             "TotalTimes": 3, "AchievedTimes": 0,
             "ExtInfoStr": '{"CondID":"1251"}', "Btn": {}}
    value.update(updates)
    return value


class FakeAdClient:
    cookie = "uin=offline; qqmusic_key=PRIVATE-COOKIE"

    def __init__(self, rows=None):
        self.rows = [ad_task()] if rows is None else deepcopy(rows)
        self.home = {"SVipPoolInfo": {"SVipPool": False, "SinglePrice": 0,
                                      "TenPrice": 0},
                     "StatusInfo": {"Status": 0}, "RemainDraws": 28}
        self.calls = []
        self.report_code = 0
        self.confirm = True

    def _medal_call(self, module, method, param):
        self.calls.append((module, method, deepcopy(param)))
        if method == "GetCardHomepage":
            return 0, deepcopy(self.home)
        if method == "GetTaskList":
            return 0, {"Svip": False, "TaskList": deepcopy(self.rows)}
        if method == "CgiTaskReport":
            if self.report_code != 0:
                return self.report_code, {}
            if self.confirm:
                for row in self.rows:
                    if (row.get("ExtInfoStr") == param.get("ExtInfoStr")
                            and row.get("AchievedTimes", 0) < row.get("TotalTimes", 0)):
                        row["AchievedTimes"] += 1
                        self.home["RemainDraws"] += 1
                        break
            return 0, {}
        raise AssertionError(method)

    def reports(self):
        return [c for c in self.calls if c[1] == "CgiTaskReport"]


class CardAdReportTests(unittest.TestCase):
    def setUp(self):
        sleep_patch = patch.object(card.time, "sleep")
        self.sleep = sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

    def test_type2_reports_until_server_confirms_full_progress(self):
        client = FakeAdClient()
        result = card.complete_free_card_ad_reports(client, POOL)
        self.assertEqual((result["attempted"], result["done"], result["pending"]),
                         (3, 1, 0))
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertTrue(result["changed"])
        self.assertEqual(len(client.reports()), 3)
        self.assertEqual(result["balance_before"], 28)
        self.assertEqual(result["balance_after"], 31)
        self.assertEqual(result["advanced"], 3)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list],
                         [card._AD_REPORT_INTERVAL] * 2)
        self.assertNotIn("PRIVATE", repr(result))
        again = card.complete_free_card_ad_reports(client, POOL)
        self.assertEqual((again["attempted"], again["done"]), (0, 0))
        self.assertIn("3/3", again["msg"])

    def test_type2_zero_progress_stops_after_one_report(self):
        client = FakeAdClient(); client.confirm = False
        result = card.complete_free_card_ad_reports(client, POOL)
        self.assertEqual((result["attempted"], result["done"], result["pending"]),
                         (1, 0, 1))
        self.assertEqual(len(client.reports()), 1)
        self.assertTrue(result["verified"])
        self.assertEqual(result["advanced"], 0)
        self.assertIn("进度仍未增长", result["stop_reason"])
        self.assertEqual(len([c for c in client.calls if c[1] == "GetTaskList"]), 4)

    def test_delayed_progress_is_confirmed_by_reads_without_resubmitting(self):
        client = FakeAdClient([ad_task(TotalTimes=1)])
        original_call = client._medal_call
        stale_rows, remaining = [], 0

        def delayed_call(module, method, param):
            nonlocal stale_rows, remaining
            if method == "CgiTaskReport":
                stale_rows, remaining = deepcopy(client.rows), 2
            result = original_call(module, method, param)
            if method == "GetTaskList" and remaining:
                remaining -= 1
                return 0, {"Svip": False, "TaskList": deepcopy(stale_rows)}
            return result

        client._medal_call = delayed_call
        result = card.complete_free_card_ad_reports(client, POOL)
        self.assertEqual((result["attempted"], result["done"], result["pending"]),
                         (1, 1, 0))
        self.assertTrue(result["ok"])
        self.assertEqual(result["advanced"], 1)
        self.assertEqual(len(client.reports()), 1)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list],
                         list(card._AD_PROGRESS_READ_DELAYS))

    def test_partial_progress_reports_increment_and_why_processing_stopped(self):
        class PartialClient(FakeAdClient):
            def _medal_call(self, module, method, param):
                if method == "CgiTaskReport":
                    self.confirm = not self.reports()
                return super()._medal_call(module, method, param)

        client = PartialClient([ad_task(TotalTimes=8)])
        result = card.complete_free_card_ad_reports(client, POOL)
        self.assertEqual((result["attempted"], result["done"], result["pending"]),
                         (2, 0, 1))
        self.assertEqual(result["advanced"], 1)
        self.assertIn("进度增加 1 次", result["msg"])
        self.assertIn("1/8", result["msg"])
        self.assertIn("已停止继续上报", result["msg"])
        self.assertEqual(len(client.reports()), 2)
        self.assertEqual(result["balance_after"], 29)

    def test_unconfirmed_task_stops_other_reports_in_this_run(self):
        second = ad_task(TaskID=18, UniqueID="second", ExtInfoStr="second-proof")
        for rejected in (False, True):
            client = FakeAdClient([ad_task(), second])
            client.confirm = False
            if rejected:
                client.report_code = 20555
            with self.subTest(rejected=rejected):
                result = card.complete_free_card_ad_reports(client, POOL)
            self.assertEqual(len(client.reports()), 1)
            self.assertEqual(result["pending"], 1)
            self.assertEqual(result["ok"], not rejected)

    def test_failed_or_invalid_readback_does_not_repeat_write(self):
        for mode in ("network", "identity", "overflow", "rollback"):
            client = FakeAdClient([ad_task(AchievedTimes=1)])
            original_call = client._medal_call

            def broken_call(module, method, param):
                result = original_call(module, method, param)
                if method == "GetTaskList" and client.reports():
                    if mode == "network":
                        raise RuntimeError("PRIVATE-COOKIE")
                    row = result[1]["TaskList"][0]
                    if mode == "identity":
                        row["UniqueID"] = "changed"
                    elif mode == "overflow":
                        row["AchievedTimes"] = 99
                    else:
                        row["AchievedTimes"] = 0
                return result

            client._medal_call = broken_call
            with self.subTest(mode=mode):
                result = card.complete_free_card_ad_reports(client, POOL)
            self.assertFalse(result["ok"])
            self.assertFalse(result["verified"])
            self.assertEqual(result["advanced"], 0)
            self.assertEqual((result["done"], result["pending"]), (0, 1))
            self.assertEqual(len(client.reports()), 1)
            self.assertNotIn("PRIVATE", repr(result))

    def test_type2_rejected_report_records_failure_and_does_not_retry(self):
        client = FakeAdClient(); client.report_code = 20555
        result = card.complete_free_card_ad_reports(client, POOL)
        self.assertEqual((result["attempted"], result["done"]), (1, 0))
        self.assertFalse(result["ok"])
        self.assertEqual(len(client.reports()), 1)
        self.assertIn("20555", result["msg"])
        self.assertNotIn("PRIVATE", repr(result))

    def test_type2_ignores_other_types_and_duplicate_proofs_stop_before_write(self):
        visit = task()
        client = FakeAdClient([visit])
        result = card.complete_free_card_ad_reports(client, POOL)
        self.assertEqual(result["attempted"], 0)
        self.assertEqual(client.reports(), [])
        dup = FakeAdClient([ad_task(), ad_task(TaskID=18, UniqueID="second")])
        with self.assertRaises(card.CardTaskError):
            card.complete_free_card_ad_reports(dup, POOL)
        self.assertEqual(dup.reports(), [])


if __name__ == "__main__":
    unittest.main()
