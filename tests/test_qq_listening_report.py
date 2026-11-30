"""Offline tests: server counters stay separate from medal completion."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import listening_report as report


class ListeningReportTests(unittest.TestCase):
    def payload(self, counters=None):
        return {"userInfo": {"uin": "12345678"},
                "listenTime": counters if counters is not None else {
                    "listenTimeSec": 110, "listenCnt": 1, "activeHour": 1}}

    def client(self, data=None, code=0, uin="12345678"):
        client = Mock()
        client.uin = uin
        client._medal_call.return_value = (code, data if data is not None else self.payload())
        return client

    def verified(self, seconds=0, count=None):
        result = {"listen_seconds": seconds, "account_binding_verified": True}
        if count is not None:
            result["listen_count"] = count
        return result

    def test_source_exact_read_request_uses_no_native_identity(self):
        client = self.client()
        self.assertEqual(report.get_daily_listening_report(client),
                         {"listen_seconds": 110, "listen_count": 1, "active_hour": 1,
                          "account_binding_verified": True})
        client._medal_call.assert_called_once_with(
            "music.individuation.ListenReportSvr", "GetBar",
            {"type": 1, "optionType": 1, "token": "", "uin": "", "version": "v2"})

    def test_private_and_unknown_response_fields_are_never_returned(self):
        client = self.client({"listenTime": {"listenTimeSec": 0, "token": "private"},
                              "userInfo": {"uin": "12345678", "nick": "private"},
                              "bar": {"secret-account": "private"}, "profile": "private"})
        self.assertEqual(report.get_daily_listening_report(client),
                         {"listen_seconds": 0, "account_binding_verified": True})

    def test_nonzero_or_boolean_rpc_code_is_rejected(self):
        for code in (1, -1, False, True, "0"):
            with self.subTest(code=code), self.assertRaises(report.ListeningReportError):
                report.get_daily_listening_report(self.client(code=code))

    def test_missing_counter_or_invalid_response_is_rejected(self):
        for data in ([], "private", {}, {"listenTime": []}, self.payload({})):
            with self.subTest(data=data), self.assertRaises(report.ListeningReportError):
                report.get_daily_listening_report(self.client(data=data))

    def test_counter_values_are_strict_nonnegative_safe_integers(self):
        for value in (None, True, False, -1, 1.5, "110", 2**53):
            with self.subTest(value=value), self.assertRaises(report.ListeningReportError):
                report.get_daily_listening_report(self.client(self.payload({"listenTimeSec": value})))

    def test_optional_counters_cannot_smuggle_strings(self):
        for key in ("listenCnt", "activeHour"):
            with self.subTest(key=key), self.assertRaises(report.ListeningReportError):
                report.get_daily_listening_report(self.client(self.payload({"listenTimeSec": 1, key: "private"})))

    def test_matching_identity_is_normalized_without_exposing_it(self):
        for saved, returned in (("12345678", 12345678), (12345678, "12345678"),
                                ("0012345678", "00012345678"),
                                ("12345678901234567890", 12345678901234567890)):
            with self.subTest(saved_type=type(saved).__name__, returned_type=type(returned).__name__):
                data = self.payload()
                data["userInfo"]["uin"] = returned
                result = report.get_daily_listening_report(self.client(data, uin=saved))
                self.assertTrue(result["account_binding_verified"])
                self.assertEqual(set(result), {"listen_seconds", "listen_count", "active_hour",
                                               "account_binding_verified"})

    def test_anonymous_invalid_or_missing_identity_blocks_zero_counters(self):
        invalid = (None, True, False, 0, -1, 1.0, 12345678.0, "", "0", "000", "-1",
                   "+12345678", " 12345678", "12345678 ", "o12345678", "１２３４５６７８",
                   "12345678.0", "private-cookie", [], {})
        for value in invalid:
            with self.subTest(value_type=type(value).__name__):
                data = self.payload({"listenTimeSec": 0})
                data["userInfo"]["uin"] = value
                with self.assertRaises(report.ListeningReportError) as caught:
                    report.get_daily_listening_report(self.client(data))
                self.assertNotIn("private", str(caught.exception))
        for user_info in (None, [], "private-cookie", {}):
            data = self.payload({"listenTimeSec": 0})
            data["userInfo"] = user_info
            with self.subTest(user_info_type=type(user_info).__name__), self.assertRaises(report.ListeningReportError):
                report.get_daily_listening_report(self.client(data))
        data = self.payload({"listenTimeSec": 0})
        del data["userInfo"]
        with self.assertRaises(report.ListeningReportError):
            report.get_daily_listening_report(self.client(data))

    def test_different_account_is_rejected_without_identity_in_error(self):
        data = self.payload({"listenTimeSec": 0})
        data["userInfo"]["uin"] = "87654321"
        with self.assertRaises(report.ListeningReportError) as caught:
            report.get_daily_listening_report(self.client(data))
        self.assertNotIn("12345678", str(caught.exception))
        self.assertNotIn("87654321", str(caught.exception))

    def test_invalid_saved_identity_stops_before_http(self):
        for value in (None, True, False, 0, -1, 1.0, "", "0", "private-cookie", "１２３"):
            client = self.client(uin=value)
            with self.subTest(value_type=type(value).__name__), self.assertRaises(report.ListeningReportError):
                report.get_daily_listening_report(client)
            client._medal_call.assert_not_called()
        client = self.client()
        del client.uin
        with self.assertRaises(report.ListeningReportError):
            report.get_daily_listening_report(client)
        client._medal_call.assert_not_called()

    def test_http_error_is_sanitized_and_not_retried(self):
        client = self.client()
        client._medal_call.side_effect = RuntimeError("private-cookie private-account")
        with self.assertRaises(report.ListeningReportError) as caught:
            report.get_daily_listening_report(client)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(client._medal_call.call_count, 1)

    def test_counter_increase_never_verifies_track_or_medal(self):
        result = report.compare_listening_reports(
            self.verified(110, 1), self.verified(320, 2))
        self.assertTrue(result["counter_advanced"])
        self.assertEqual(result["delta_seconds"], 210)
        self.assertEqual(result["delta_count"], 1)
        self.assertFalse(result["track_attributed"])
        self.assertFalse(result["medal_verified"])
        self.assertTrue(result["account_binding_verified"])

    def test_unchanged_counter_is_not_a_success(self):
        result = report.compare_listening_reports(self.verified(), self.verified())
        self.assertEqual(result["delta_seconds"], 0)
        self.assertFalse(result["counter_advanced"])

    def test_possible_day_reset_does_not_become_a_negative_listen(self):
        result = report.compare_listening_reports(
            self.verified(1000, 5), self.verified(20, 1))
        self.assertTrue(result["counter_decreased"])
        self.assertIsNone(result["delta_seconds"])
        self.assertIsNone(result["delta_count"])
        self.assertFalse(result["medal_verified"])

    def test_compare_rejects_missing_or_untrusted_counters(self):
        for before, after in ((None, {}), ({}, {}),
                              (self.verified(True), self.verified(1)),
                              (self.verified(1), self.verified("private"))):
            with self.subTest(before=before, after=after), self.assertRaises(report.ListeningReportError):
                report.compare_listening_reports(before, after)

    def test_compare_requires_both_binding_flags_to_be_exactly_true(self):
        for flag in (None, False, 0, 1, "true", [], {}):
            unverified = {"listen_seconds": 0, "account_binding_verified": flag}
            for before, after in ((unverified, self.verified(210)),
                                  (self.verified(0), unverified)):
                with self.subTest(flag_type=type(flag).__name__), self.assertRaises(report.ListeningReportError):
                    report.compare_listening_reports(before, after)
        with self.assertRaises(report.ListeningReportError):
            report.compare_listening_reports({"listen_seconds": 0}, self.verified(210))


if __name__ == "__main__":
    unittest.main()
