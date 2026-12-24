import importlib.util
import io
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from email.message import Message
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit


MODULE_PATH = Path(__file__).resolve().parents[1] / "vendor" / "doubao_checkin.py"
SPEC = importlib.util.spec_from_file_location("doubao_checkin_http_test", MODULE_PATH)
doubao = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(doubao)


class DoubaoHttpCheckinTests(TestCase):
    def setUp(self):
        self.cookies = ([{"name": "sessionid", "value": "test-session", "domain": ".doubao.com"}], "test")

    def test_checkin_uses_discovered_campaign_and_confirmed_response(self):
        responses = [
            (200, {"code": 0, "data": {"ug_campaign_info": {"campaign_group_code": "campaign-x"}}}),
            (200, {"code": 0, "data": {"main_page_info": {"buttons": []}}}),
            (200, {"code": 0, "data": {"checked_in": True}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()

        self.assertEqual((result["ok"], result["status"]), (True, "success"))
        self.assertEqual(post.call_args_list[0].args[:2], ("/alice/basic/launch", None))
        self.assertEqual(post.call_args_list[1].args[:2], ("/alice/ug/campaign/landing/get", {"scene": "campaign-x"}))
        self.assertEqual(post.call_args_list[2].args[:2], ("/alice/ug/campaign/landing/checkin", {"scene": "campaign-x"}))

    def test_explicit_existing_state_short_circuits_mutating_checkin(self):
        responses = [
            (200, {"code": 0, "data": {"ug_campaign_info": {"campaign_group_code": "campaign-x"}}}),
            (200, {"code": 0, "data": {"checked_in": True}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()

        self.assertEqual(result["status"], "already")
        self.assertEqual(post.call_count, 2)

    def test_campaign_code_accepts_stringified_data_and_camel_case_fields(self):
        responses = [
            (200, {"code": 0, "data": '{"ugCampaignInfo": {"campaignGroupCode": "campaign-x"}}'}),
            (200, {"code": 0, "data": {"main_page_info": {"buttons": []}}}),
            (200, {"code": 0, "data": {"checked_in": True}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()

        self.assertEqual((result["ok"], result["status"]), (True, "success"))
        self.assertEqual(post.call_args_list[1].args[:2],
                         ("/alice/ug/campaign/landing/get", {"scene": "campaign-x"}))

    def test_campaign_code_accepts_top_level_launch_metadata(self):
        responses = [
            (200, {"code": 0, "ug_campaign_info": {"campaign_group_code": "campaign-x"}}),
            (200, {"code": 0, "data": {"main_page_info": {"buttons": []}}}),
            (200, {"code": 0, "data": {"checked_in": True}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()

        self.assertEqual((result["ok"], result["status"]), (True, "success"))
        self.assertEqual(post.call_args_list[1].args[:2],
                         ("/alice/ug/campaign/landing/get", {"scene": "campaign-x"}))

    def test_missing_campaign_code_does_not_submit_checkin(self):
        responses = [(200, {"code": 0, "data": {"campaigns": [], "secret": "do-not-log"}})]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()

        self.assertEqual(result["status"], "failed")
        self.assertEqual(post.call_count, 1)
        self.assertIn("campaign_group_code", result["message"])
        self.assertIn("campaigns", result["message"])
        self.assertNotIn("do-not-log", result["message"])

    def test_missing_success_flag_is_not_reported_as_success(self):
        responses = [
            (200, {"code": 0, "data": {"ug_campaign_info": {"campaign_group_code": "campaign-x"}}}),
            (200, {"code": 0, "data": {"main_page_info": {"buttons": []}}}),
            (200, {"code": 0, "data": {"credits": 200}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses):
            result = doubao.checkin_http()

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertIn("checked_in", result["message"])

    def test_no_local_credentials_fails_without_network(self):
        with patch.object(doubao, "read_client_cookies", return_value=([], "no client session")), \
             patch.object(doubao, "_doubao_post") as post:
            result = doubao.checkin_http()

        self.assertFalse(result["ok"])
        self.assertIn("Cookie", result["message"])
        post.assert_not_called()

    def test_dry_run_does_not_send_http_requests(self):
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post") as post:
            result = doubao.checkin_http(dry=True)

        self.assertEqual(result["status"], "skipped")
        post.assert_not_called()

    def test_saved_account_cookie_is_used_without_reading_current_profile(self):
        responses = [
            (200, {"code": 0, "data": {"ug_campaign_info": {"campaign_group_code": "campaign-x"}}}),
            (200, {"code": 0, "data": {"main_page_info": {"buttons": []}}}),
            (200, {"code": 0, "data": {"checked_in": True}}),
        ]
        with patch.object(doubao, "read_client_cookies") as read_local, \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http(credential={"cookies": "sessionid=selected-account"})

        self.assertEqual(result["status"], "success")
        read_local.assert_not_called()
        self.assertTrue(all(call.args[2] == "sessionid=selected-account"
                            for call in post.call_args_list))

    def test_cookie_header_keeps_only_doubao_cookie_values(self):
        cookie = doubao._cookie_header([
            {"name": "sid", "value": "abc", "domain": ".doubao.com"},
            {"name": "other", "value": "xyz", "domain": ".example.com"},
        ])
        self.assertEqual(cookie, "sid=abc")

    def test_cookie_header_filters_expiry_exact_domain_and_path(self):
        cookies = [
            {"name": "sessionid", "value": "active", "domain": ".doubao.com", "expires": 2000},
            {"name": "expired", "value": "old", "domain": ".doubao.com", "expires": 999},
            {"name": "attacker", "value": "bad", "domain": "attacker-doubao.com"},
            {"name": "suffix", "value": "bad", "domain": "doubao.com.example.com"},
            {"name": "subdomain", "value": "bad", "domain": "api.doubao.com"},
            {"name": "passport", "value": "private", "domain": ".doubao.com", "path": "/passport"},
        ]
        with patch.object(doubao.time, "time", return_value=1000):
            self.assertEqual(doubao._cookie_header(cookies), "sessionid=active")
            self.assertEqual(doubao._cookie_header(cookies, "/passport/login"),
                             "sessionid=active; passport=private")
            self.assertNotIn("passport", doubao._cookie_header(cookies, "/passportish"))

    def test_expired_session_does_not_replace_working_cache(self):
        expired = [{"name": "sessionid", "value": "old", "domain": ".doubao.com", "expires": 999}]
        active = [{"name": "sessionid", "value": "active", "domain": ".doubao.com", "expires": 2000}]
        with patch.dict(doubao.os.environ, {"DOUBAO_PROFILE": ""}), \
             patch.object(doubao.time, "time", return_value=1000), \
             patch.object(doubao, "_read_client_cookies_live", return_value=(expired, "expired")), \
             patch.object(doubao, "_load_cookie_cache", return_value=(active, "cached")), \
             patch.object(doubao, "_save_cookie_cache") as save:
            self.assertEqual(doubao.read_client_cookies(), (active, "cached"))
        save.assert_not_called()

    def test_forced_profile_never_uses_another_profiles_cache(self):
        with patch.dict(doubao.os.environ, {"DOUBAO_PROFILE": "Default"}), \
             patch.object(doubao, "_read_client_cookies_live", return_value=([], "expired")), \
             patch.object(doubao, "_load_cookie_cache") as load:
            self.assertEqual(doubao.read_client_cookies(), ([], "expired"))
        load.assert_not_called()

    def test_save_cache_refuses_expired_only_sessions(self):
        with patch.object(doubao.time, "time", return_value=1000), \
             patch.object(doubao, "_cache_protect") as protect:
            doubao._save_cookie_cache([
                {"name": "sessionid", "value": "old", "domain": ".doubao.com", "expires": 999},
                {"name": "tracking", "value": "active", "domain": ".doubao.com", "expires": 2000},
            ])
        protect.assert_not_called()

    def test_post_sends_official_desktop_context_and_header(self):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b'{"code":0,"data":{}}'
        with patch.object(doubao.urllib.request, "urlopen", return_value=response) as open_url:
            doubao._doubao_post("/alice/basic/launch", None, "sessionid=test; i18next=zh-CN; flow_user_country=CN")
        request = open_url.call_args.args[0]
        params = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(params["aid"], ["582478"])
        self.assertEqual(params["device_platform"], ["web"])
        self.assertEqual(params["doubao_device_platform"], ["desktop"])
        self.assertEqual(params["runtime"], ["web"])
        self.assertEqual(params["web_platform"], ["desktop"])
        self.assertEqual(params["language"], ["zh"])
        self.assertEqual(request.get_header("Agw-js-conv"), "str")
        self.assertEqual(request.data, b"")

    def test_business_failure_retains_only_safe_upstream_log_id(self):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b'{"code":710010702,"msg":"system error"}'
        headers = Message()
        headers["X-Tt-Logid"] = "20261130000050TESTCLAIM"
        headers["Set-Cookie"] = "private-cookie-do-not-log"
        response.__enter__.return_value.headers = headers
        with patch.object(doubao.urllib.request, "urlopen", return_value=response) as open_url:
            status, result = doubao._doubao_post("/alice/ug/campaign/landing/checkin", {"scene": "test"}, "sessionid=test")
        self.assertEqual(status, 200)
        self.assertEqual(result["_http_log_id"], "20261130000050TESTCLAIM")
        self.assertIn("logId=20261130000050TESTCLAIM", doubao._response_error(result))
        self.assertNotIn("private-cookie-do-not-log", json.dumps(result))
        self.assertEqual(open_url.call_count, 1)

    def test_http_error_retains_safe_upstream_log_id(self):
        headers = Message()
        headers["x-tt-logid"] = "20261130000050TESTHTTPERROR"
        error = doubao.urllib.error.HTTPError("https://www.doubao.com/test", 503, "unavailable",
                                             headers, io.BytesIO(b'{"code":503,"msg":"unavailable"}'))
        with patch.object(doubao.urllib.request, "urlopen", side_effect=error) as open_url:
            status, result = doubao._doubao_post("/test", None, "sessionid=test")
        self.assertEqual(status, 503)
        self.assertIn("logId=20261130000050TESTHTTPERROR", doubao._response_error(result))
        self.assertEqual(open_url.call_count, 1)

    def test_success_response_is_not_enriched_with_log_id(self):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b'{"code":0,"msg":"","data":{"checked_in":true}}'
        response.__enter__.return_value.headers = {"x-tt-logid": "20261130000050TESTSUCCESS"}
        with patch.object(doubao.urllib.request, "urlopen", return_value=response):
            status, result = doubao._doubao_post("/test", None, "sessionid=test")
        self.assertEqual(status, 200)
        self.assertNotIn("_http_log_id", result)
        self.assertEqual(doubao._response_error(result), "")

    def test_missing_invalid_or_unreadable_log_id_does_not_change_failure(self):
        bad_headers = MagicMock()
        bad_headers.get.side_effect = RuntimeError("header unavailable")
        for headers in (None, {}, bad_headers, {"x-tt-logid": "bad\nvalue"},
                        {"x-tt-logid": "x" * 129}, {"x-tt-logid": object()}):
            with self.subTest(headers_type=type(headers).__name__):
                response = MagicMock()
                response.__enter__.return_value.status = 200
                response.__enter__.return_value.read.return_value = b'{"code":710010702,"msg":"system error"}'
                response.__enter__.return_value.headers = headers
                with patch.object(doubao.urllib.request, "urlopen", return_value=response) as open_url:
                    _, result = doubao._doubao_post("/test", None, "sessionid=test")
                self.assertNotIn("_http_log_id", result)
                self.assertNotIn("logId=", doubao._response_error(result))
                self.assertEqual(result["code"], 710010702)
                self.assertEqual(open_url.call_count, 1)
        body_with_untrusted_metadata = {"code": 710010702, "msg": "system error",
                                        "_http_log_id": "UNTRUSTEDBODYTRACE"}
        result = doubao._with_failure_log_id(200, body_with_untrusted_metadata, {})
        self.assertNotIn("_http_log_id", result)
        self.assertNotIn("UNTRUSTEDBODYTRACE", doubao._response_error(result))

    def _v3_responses(self, daily_state):
        task = {"campaign_code": "daily_signin", "daily_checkin": daily_state}
        return [
            (200, {"code": 0, "data": {"ug_campaign_info": {"campaign_group_code": doubao.V3_CAMPAIGN_CODE}}}),
            (200, {"code": 0, "data": {"tasks": [task]}}),
        ]

    def test_v3_daily_checkin_reads_actual_task_state_and_submits(self):
        responses = self._v3_responses({"checked_in_today": False}) + [
            (200, {"code": 0, "data": {"checked_in": True, "idempotent": False}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()
        self.assertEqual(result["status"], "success")
        self.assertEqual(post.call_args_list[1].args[:2],
                         ("/alice/ug/campaign/v3/detail/", {"campaign_group_code": doubao.V3_CAMPAIGN_CODE}))
        self.assertEqual(post.call_args_list[2].args[:2],
                         ("/alice/ug/campaign/landing/checkin", {"scene": doubao.V3_CAMPAIGN_CODE}))

    def test_v3_existing_daily_state_never_submits(self):
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=self._v3_responses({"checked_in_today": True})) as post:
            result = doubao.checkin_http()
        self.assertEqual(result["status"], "already")
        self.assertEqual(post.call_count, 2)

    def test_v3_completed_document_task_is_claimed_and_rechecked(self):
        completed = {"campaign_code": "document_task", "task_id": "document-instance",
                     "task_status": 2, "reward_mode": 1}
        rewarded = {**completed, "task_status": 3}
        with patch.object(doubao, "_doubao_post", side_effect=[
            (200, {"code": 0, "data": {}}),
            (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE,
                                               "tasks": [rewarded]}}),
        ]) as post:
            result = doubao._claim_completed_v3_tasks([completed], doubao.V3_CAMPAIGN_CODE, "sessionid=test")
        self.assertEqual(result, {"attempted": 1, "rewarded": 1, "claim_failed": 0,
                                 "unconfirmed": 0,
                                 "items": [{"campaign_code": "document_task", "status": "rewarded"}]})
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].args[:2],
                         ("/alice/ug/campaign/item/reward/claim/",
                          {"task_id": "document-instance"}))
        self.assertEqual(post.call_args_list[1].args[:2],
                         ("/alice/ug/campaign/v3/detail/",
                          {"campaign_group_code": doubao.V3_CAMPAIGN_CODE}))

    def test_v3_daily_work_task_uses_only_returned_special_claim_fields(self):
        completed = {"campaign_code": "pc_task_complete_work_task_daily",
                     "task_id": "instance-123", "campaign_group_code": "returned-group",
                     "task_status": "completed", "reward_mode": "CompleteThenClaim"}
        rewarded = {**completed, "task_status": "rewarded"}
        with patch.object(doubao, "_doubao_post", side_effect=[
            (200, {"code": 0, "data": {}}),
            (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE,
                                               "tasks": [rewarded]}}),
        ]) as post:
            result = doubao._claim_completed_v3_tasks([completed], doubao.V3_CAMPAIGN_CODE, "sessionid=test")
        self.assertEqual(result["rewarded"], 1)
        self.assertEqual(post.call_args_list[0].args[:2],
                         ("/alice/ug/campaign/item/reward/claim/",
                          {"task_id": "instance-123", "campaign_group_code": "returned-group",
                           "campaign_item_code": "pc_task_complete_work_task_daily"}))

    def test_v3_direct_claim_task_uses_campaign_and_item_codes_without_task_id(self):
        available = {"campaign_code": "team_trial", "task_status": 1, "reward_mode": 2,
                     "campaign_group_code": "returned-group"}
        claimed = {**available, "task_status": 3}
        with patch.object(doubao, "_doubao_post", side_effect=[
            (200, {"code": 0, "data": {}}),
            (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE,
                                               "tasks": [claimed]}}),
        ]) as post:
            result = doubao._claim_completed_v3_tasks([available], doubao.V3_CAMPAIGN_CODE, "sessionid=test")
        self.assertEqual(result["rewarded"], 1)
        self.assertEqual(post.call_args_list[0].args[:2],
                         ("/alice/ug/campaign/item/reward/claim/",
                          {"task_id": "", "campaign_group_code": "returned-group",
                           "campaign_item_code": "team_trial"}))

    def test_v3_unknown_created_direct_claim_or_incomplete_daily_work_tasks_are_skipped(self):
        tasks = [
            {"campaign_code": "unknown", "task_status": 0, "reward_mode": 1},
            {"campaign_code": "not_done", "task_status": 1, "reward_mode": 1},
            {"campaign_code": "direct_unknown", "task_status": 0, "reward_mode": 2},
            {"campaign_code": "unmapped_status", "task_status": 5, "reward_mode": 2},
            {"campaign_code": "pc_task_complete_work_task_daily",
             "task_status": 2, "reward_mode": 1},
            {"campaign_code": "completed_without_instance", "task_status": 2,
             "reward_mode": 1},
        ]
        with patch.object(doubao, "_doubao_post") as post:
            result = doubao._claim_completed_v3_tasks(tasks, doubao.V3_CAMPAIGN_CODE, "sessionid=test")
        self.assertIsNone(result)
        post.assert_not_called()

    def test_v3_task_claim_error_is_not_reported_as_rewarded(self):
        completed = {"campaign_code": "document_task", "task_id": "document-instance",
                     "task_status": 2, "reward_mode": 1}
        still_completed = {**completed, "task_status": 2}
        with patch.object(doubao, "_doubao_post", side_effect=[
            (200, {"code": 710010703, "msg": "claim rejected"}),
            (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE,
                                               "tasks": [still_completed]}}),
        ]) as post:
            result = doubao._claim_completed_v3_tasks([completed], doubao.V3_CAMPAIGN_CODE, "sessionid=test")
        self.assertEqual(result["claim_failed"], 1)
        self.assertEqual(result["rewarded"], 0)
        self.assertEqual(result["items"][0]["status"], "claim_failed")
        self.assertEqual(post.call_count, 2)

    def test_v3_other_completed_rewards_are_claimed_even_when_daily_signin_is_already_done(self):
        document = {"campaign_code": "document_task", "task_id": "document-instance",
                    "task_status": 2, "reward_mode": 1}
        rewarded = {**document, "task_status": 3}
        responses = [
            (200, {"code": 0, "data": {"ug_campaign_info": {
                "campaign_group_code": doubao.V3_CAMPAIGN_CODE}}}),
            (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE, "tasks": [
                {"campaign_code": "daily_signin", "daily_checkin": {"checked_in_today": True}},
                document]} }),
            (200, {"code": 0, "data": {}}),
            (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE,
                                               "tasks": [rewarded]}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()
        self.assertEqual((result["ok"], result["status"]), (True, "already"))
        self.assertEqual(result["task_rewards"]["rewarded"], 1)
        self.assertIn("其他任务领奖：已确认 1 项", result["message"])
        self.assertEqual(post.call_count, 4)
        self.assertEqual(post.call_args_list[2].args[0], "/alice/ug/campaign/item/reward/claim/")

    def test_v3_unknown_daily_state_or_missing_task_never_submits(self):
        for data in ({"tasks": []}, {"campaign_code": "other-campaign", "tasks": [{"campaign_code": "daily_signin", "daily_checkin": {"checked_in_today": False}}]},
                     {"tasks": [{"campaign_code": "daily_signin"}]},
                     {"tasks": [{"campaign_code": "daily_signin", "daily_checkin": {"checked_in_today": "false"}}]}):
            with self.subTest(data=data):
                responses = [self._v3_responses({})[0], (200, {"code": 0, "data": data})]
                with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
                     patch.object(doubao, "_doubao_post", side_effect=responses) as post:
                    result = doubao.checkin_http()
                self.assertEqual(result["status"], "failed")
                self.assertEqual(post.call_count, 2)

    def test_v3_idempotent_receipt_is_already(self):
        responses = self._v3_responses({"checked_in_today": False}) + [
            (200, {"code": 0, "data": {"checked_in": True, "idempotent": True}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses):
            self.assertEqual(doubao.checkin_http()["status"], "already")

    def test_v3_error_messages_cannot_report_an_unconfirmed_claim_as_already(self):
        receipts = [
            (500, {"code": 500, "msg": "request already processing"}),
            (200, {"code": 710010703, "msg": "其他奖励已领取，本次失败",
                   "data": {"checked_in": True}}),
            (503, {"code": 0, "msg": "今日已签到", "data": {"checked_in": True}}),
        ]
        for receipt in receipts:
            with self.subTest(receipt=receipt):
                responses = self._v3_responses({"checked_in_today": False}) + [receipt]
                with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
                     patch.object(doubao, "_doubao_post", side_effect=responses) as post:
                    result = doubao.checkin_http()
                self.assertEqual((result["ok"], result["status"]), (False, "failed"))
                self.assertEqual(post.call_count, 3)

    def test_v3_claim_requires_boolean_true_even_with_already_message(self):
        for checked_in in (None, False, 1, "1", "true", "yes"):
            with self.subTest(checked_in=checked_in):
                responses = self._v3_responses({"checked_in_today": False}) + [
                    (200, {"code": 0, "msg": "今日已签到", "data": {"checked_in": checked_in}}),
                ]
                with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
                     patch.object(doubao, "_doubao_post", side_effect=responses) as post:
                    result = doubao.checkin_http()
                self.assertEqual((result["ok"], result["status"]), (False, "failed"))
                self.assertEqual(post.call_count, 3)

                self.assertIn("缺少 data.checked_in=true", result["message"])

    def test_v3_boolean_receipt_determines_success_despite_already_message(self):
        responses = self._v3_responses({"checked_in_today": False}) + [
            (200, {"code": 0, "msg": "今日已签到",
                   "data": {"checked_in": True, "idempotent": False}}),
        ]
        with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
             patch.object(doubao, "_doubao_post", side_effect=responses) as post:
            result = doubao.checkin_http()
        self.assertEqual((result["ok"], result["status"]), (True, "success"))
        self.assertEqual(post.call_count, 3)

    def test_legacy_already_message_and_truthy_receipt_remain_compatible(self):
        receipts = [
            ((200, {"code": 710010703, "msg": "今日已领取"}), "already"),
            ((200, {"code": 0, "data": {"checked_in": "yes"}}), "success"),
        ]
        for receipt, expected_status in receipts:
            with self.subTest(receipt=receipt):
                responses = [
                    (200, {"code": 0, "data": {"ug_campaign_info": {"campaign_group_code": "campaign-x"}}}),
                    (200, {"code": 0, "data": {"main_page_info": {"buttons": []}}}),
                    receipt,
                ]
                with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
                     patch.object(doubao, "_doubao_post", side_effect=responses) as post:
                    result = doubao.checkin_http()
                self.assertEqual((result["ok"], result["status"]), (True, expected_status))
                self.assertEqual(post.call_count, 3)

    def test_v3_business_failure_rechecks_state_without_retrying_checkin(self):
        def detail(state, campaign_code=doubao.V3_CAMPAIGN_CODE):
            return (200, {"code": 0, "data": {"campaign_code": campaign_code, "tasks": [
                {"campaign_code": "daily_signin", "daily_checkin": {"checked_in_today": state}},
            ]}})

        cases = [
            ("checked_in", detail(True), True, "already", "回执异常，复核确认今日已签到"),
            ("not_checked_in", detail(False), False, "failed", "复核确认今日未签到"),
            ("unknown", detail(None), False, "failed", "复核状态未确认"),
            ("string_flag", detail("true"), False, "failed", "复核状态未确认"),
            ("missing_task", (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE, "tasks": []}}),
             False, "failed", "复核状态未确认"),
            ("read_failed", (500, {"code": 500, "msg": "unavailable"}), False, "failed", "复核状态未确认"),
            ("read_exception", OSError("unavailable"), False, "failed", "复核状态未确认"),
            ("mismatched_group", detail(True, "other-campaign"), False, "failed", "复核状态未确认"),
            ("missing_group", detail(True, None), False, "failed", "复核状态未确认"),
        ]
        for name, verification, ok, status, message in cases:
            with self.subTest(name=name):
                responses = self._v3_responses({"checked_in_today": False}) + [
                    (200, {"code": 710010702, "msg": "系统错误", "data": None}), verification,
                ]
                with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
                     patch.object(doubao, "_doubao_post", side_effect=responses) as post:
                    result = doubao.checkin_http()
                self.assertEqual((result["ok"], result["status"]), (ok, status))
                self.assertIn(message, result["message"])
                if not ok:
                    self.assertIn("710010702", result["message"])
                    self.assertIn("系统错误", result["message"])
                self.assertEqual(post.call_count, 4)
                self.assertEqual(post.call_args_list[3].args, post.call_args_list[1].args)
                self.assertEqual(sum(call.args[0] == "/alice/ug/campaign/landing/checkin"
                                     for call in post.call_args_list), 1)

    def test_failed_claim_keeps_its_log_id_after_detail_recheck(self):
        verifications = [
            (200, {"code": 710010702, "msg": "detail unavailable", "_http_log_id": "20261130000051DETAILTRACE"}),
            (200, {"code": 0, "data": {"campaign_code": doubao.V3_CAMPAIGN_CODE, "tasks": [
                {"campaign_code": "daily_signin", "daily_checkin": {"checked_in_today": False}}]},
                "_http_log_id": "20261130000051DETAILTRACE"}),
        ]
        for verification in verifications:
            with self.subTest(verification_code=verification[1]["code"]):
                responses = self._v3_responses({"checked_in_today": False}) + [
                    (200, {"code": 710010702, "msg": "system error", "_http_log_id": "20261130000050CLAIMTRACE"}),
                    verification,
                ]
                with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
                     patch.object(doubao, "_doubao_post", side_effect=responses) as post:
                    result = doubao.checkin_http()
                self.assertEqual(result["status"], "failed")
                self.assertIn("logId=20261130000050CLAIMTRACE", result["message"])
                self.assertNotIn("DETAILTRACE", result["message"])
                self.assertEqual(post.call_count, 4)
                self.assertEqual(sum(call.args[0] == "/alice/ug/campaign/landing/checkin"
                                     for call in post.call_args_list), 1)

    def test_other_failures_and_legacy_do_not_recheck_or_retry(self):
        for name, responses in [
            ("unauthorized", self._v3_responses({"checked_in_today": False}) + [
                (401, {"code": 710010702, "msg": "系统错误"})]),
            ("forbidden", self._v3_responses({"checked_in_today": False}) + [
                (403, {"code": 710010702, "msg": "系统错误"})]),
            ("other_business_error", self._v3_responses({"checked_in_today": False}) + [
                (200, {"code": 710010703, "msg": "其他错误"})]),
            ("legacy", [
                (200, {"code": 0, "data": {"ug_campaign_info": {"campaign_group_code": "campaign-x"}}}),
                (200, {"code": 0, "data": {"main_page_info": {"buttons": []}}}),
                (200, {"code": 710010702, "msg": "系统错误"})]),
        ]:
            with self.subTest(name=name):
                with patch.object(doubao, "read_client_cookies", return_value=self.cookies), \
                     patch.object(doubao, "_doubao_post", side_effect=responses) as post:
                    result = doubao.checkin_http()
                self.assertEqual((result["ok"], result["status"]), (False, "failed"))
                self.assertEqual(post.call_count, 3)
                self.assertEqual(sum(call.args[0] == "/alice/ug/campaign/landing/checkin"
                                     for call in post.call_args_list), 1)


class DoubaoClientVersionTests(TestCase):
    def test_version_comes_from_active_install_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Doubao.ini").write_text("active-app", encoding="utf-8")
            (root / "active-app").mkdir()
            (root / "active-app/manifest.json").write_text(json.dumps({"version": "2.32.6"}), encoding="utf-8")
            with patch.dict(doubao.os.environ, {"DOUBAO_CLIENT_UA_VERSION": ""}), \
                 patch.object(doubao, "_client_install_roots", return_value=[root]):
                self.assertEqual(doubao._detect_client_version(), "2.32.6")

    def test_explicit_version_override_has_priority(self):
        with patch.dict(doubao.os.environ, {"DOUBAO_CLIENT_UA_VERSION": "2.35.1"}), \
             patch.object(doubao, "_client_install_roots") as roots:
            self.assertEqual(doubao._detect_client_version(), "2.35.1")
        roots.assert_not_called()

    def test_invalid_manifest_uses_compatible_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "manifest.json").write_text(json.dumps({"version": "bad\r\nheader"}), encoding="utf-8")
            with patch.dict(doubao.os.environ, {"DOUBAO_CLIENT_UA_VERSION": "bad"}), \
                 patch.object(doubao, "_client_install_roots", return_value=[root]):
                self.assertEqual(doubao._detect_client_version(), "2.33.3")

    @staticmethod
    def _runtime_source(expression):
        return ('z.O.setParams((e=client.pcVersion,{runtime:()=>kind.web,pc_version:e,'
                f'runtime_version:()=>{expression},chromium_version:()=>get("chromiumVersion")}}))')

    def _write_runtime_source(self, root, source, app="app", entry="entry-moa"):
        path = root / app / "local_webcontents/apps" / entry / "main.js"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def test_runtime_version_comes_only_from_active_entry_registration(self):
        for entry in ("entry-moa", "entry-main"):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "Doubao.ini").write_text("active-app", encoding="utf-8")
                self._write_runtime_source(root, self._runtime_source('"9.99.9"'))
                self._write_runtime_source(root, self._runtime_source('"3.47.3"'), "active-app", entry)
                (root / "active-app/manifest.json").write_text(json.dumps({"version": "2.38.12"}), encoding="utf-8")
                with patch.dict(doubao.os.environ, {"DOUBAO_CLIENT_UA_VERSION": ""}), \
                     patch.object(doubao, "_client_install_roots", return_value=[root]):
                    self.assertEqual(doubao._detect_client_runtime_version(), "3.47.3")
                    self.assertEqual(doubao._detect_client_version(), "2.38.12")

    def test_invalid_or_unregistered_runtime_does_not_match_other_versions(self):
        sources = [
            self._runtime_source('"bad"'), self._runtime_source('"3.47"'),
            self._runtime_source('"3.47.3-preview"'), self._runtime_source("getRuntimeVersion()"),
            self._runtime_source('"3.47.3\''),
            'const metadata={runtime_version:()=>"3.47.3",pc_version:()=>"2.38.12"};',
            'z.O.setParams((e=client.pcVersion,{runtime:()=>kind.web,pc_version:()=>"2.38.12",chromium_version:()=>"147.0.0.0"}))',
        ]
        for source in sources:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self._write_runtime_source(root, source)
                with patch.object(doubao, "_client_install_roots", return_value=[root]):
                    self.assertEqual(doubao._detect_client_runtime_version(), "3.42.0")

    def test_missing_or_conflicting_active_runtime_uses_fallback_not_old_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root, old_root = Path(directory) / "active", Path(directory) / "old"
            (root / "app").mkdir(parents=True)
            self._write_runtime_source(old_root, self._runtime_source('"9.99.9"'))
            with patch.object(doubao, "_client_install_roots", return_value=[root, old_root]):
                self.assertEqual(doubao._detect_client_runtime_version(), "3.42.0")
                self._write_runtime_source(root, self._runtime_source('"3.47.3"'))
                self._write_runtime_source(root, self._runtime_source('"3.46.11"'), entry="entry-main")
                self.assertEqual(doubao._detect_client_runtime_version(), "3.42.0")

    def test_common_params_keep_pc_and_runtime_versions_separate(self):
        with patch.object(doubao, "CLIENT_UA_VERSION", "2.38.12"), \
             patch.object(doubao, "CLIENT_RUNTIME_VERSION", "3.47.3"):
            params = doubao._doubao_common_params("")
        self.assertEqual(params["pc_version"], "2.38.12")
        self.assertEqual(params["doubao_pc_version"], "2.38.12")
        self.assertEqual(params["runtime_version"], "3.47.3")


class DoubaoProfileSelectionTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for label, expires, token in [("Default", 999, "old-default"), ("Profile 2", 2000, "active-profile2")]:
            folder = self.root / label
            folder.mkdir()
            with closing(sqlite3.connect(folder / "Cookies")) as db:
                db.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, encrypted_value BLOB, path TEXT, is_secure INTEGER, is_httponly INTEGER, expires_utc INTEGER)")
                db.execute("INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (".doubao.com", "sessionid", token.encode(), "/", 1, 1, int((expires + 11644473600) * 1_000_000)))
                db.execute("INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (".doubao.com", "tracking", label.encode(), "/", 1, 1, 0))
                db.commit()

    def _read(self, forced=""):
        def copy(source, target):
            shutil.copy(source, target)
            return True, "test"
        with patch.object(doubao.sys, "platform", "win32"), \
             patch.dict(doubao.os.environ, {"DOUBAO_PROFILE": forced}), \
             patch.object(doubao.time, "time", return_value=1000), \
             patch.object(doubao, "_windows_client_roots", return_value=[self.root]), \
             patch.object(doubao, "_windows_os_crypt_key", return_value=b"test"), \
             patch.object(doubao, "_decrypt_cookie_windows", side_effect=lambda blob, key: blob.decode()), \
             patch.object(doubao, "_copy_cookie_database", side_effect=copy):
            return doubao._read_client_cookies_live()

    def _read_profiles(self):
        def copy(source, target):
            shutil.copy(source, target)
            return True, "test"
        with patch.object(doubao.sys, "platform", "win32"), \
             patch.dict(doubao.os.environ, {"DOUBAO_PROFILE": ""}), \
             patch.object(doubao.time, "time", return_value=1000), \
             patch.object(doubao, "_windows_client_roots", return_value=[self.root]), \
             patch.object(doubao, "_windows_os_crypt_key", return_value=b"test"), \
             patch.object(doubao, "_decrypt_cookie_windows", side_effect=lambda blob, key: blob.decode()), \
             patch.object(doubao, "_copy_cookie_database", side_effect=copy):
            return doubao._read_client_cookies_live(all_profiles=True)

    def test_expired_default_cannot_mask_active_profile2(self):
        cookies, note = self._read()
        self.assertIn("Profile 2", note)
        self.assertEqual(next(c["value"] for c in cookies if c["name"] == "sessionid"), "active-profile2")
        self.assertNotIn("Default", {c["value"] for c in cookies})

    def test_forced_expired_or_unknown_profile_does_not_select_profile2(self):
        for forced in ("Default", "Not Present"):
            with self.subTest(forced=forced):
                cookies, note = self._read(forced)
                self.assertEqual(cookies, [])

    def test_import_reads_each_active_profile_without_merging_cookies(self):
        for label, token in (("Default", "active-default"), ("Profile 2", "active-profile2")):
            db = sqlite3.connect(self.root / label / "Cookies")
            try:
                db.execute("UPDATE cookies SET encrypted_value=?, expires_utc=? WHERE name='sessionid'",
                           (token.encode(), int((3000 + 11644473600) * 1_000_000)))
                db.commit()
            finally:
                db.close()

        profiles, note = self._read_profiles()

        self.assertIn("2 个独立 Profile", note)
        self.assertEqual([name for name, _cookies in profiles], ["Default", "Profile 2"])
        self.assertEqual([next(c["value"] for c in cookies if c["name"] == "sessionid")
                          for _name, cookies in profiles], ["active-default", "active-profile2"])

