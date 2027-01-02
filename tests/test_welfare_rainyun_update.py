"""雨云新版协议与写入后核验：只使用离线替身，不发网络请求。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.welfare import core, rainyun


def signer_fake(*, statuses=(False, True), points=(100, 600), accepted=True, unknown=False):
    signer = Mock()
    signer.check_sign_status.side_effect = list(statuses)
    signer.get_points.side_effect = list(points)
    signer.do_checkin.return_value = (accepted, "签到成功" if accepted else "签到结果待确认")
    signer.write_unknown = unknown
    return signer


class RainyunIsolatedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        patched_home = patch.object(core, "HOME", self.home)
        patched_home.start()
        self.addCleanup(patched_home.stop)
        network = patch.object(requests.sessions.Session, "request", side_effect=AssertionError("network prohibited"))
        network.start()
        self.addCleanup(network.stop)


class RainyunNewProtocolTests(RainyunIsolatedTests):
    def test_password_mode_sends_new_reward_and_cap_token(self):
        signer = rainyun.Signer("u", "p", lambda _message: None)
        signer.reward, signer.cap_token = "ticket", "provided-valid-token"
        with patch.object(signer, "fetch_csrf", return_value=True), patch.object(
            signer.sess, "post", return_value={"code": 200}
        ) as post:
            self.assertTrue(signer.do_checkin()[0])
        self.assertEqual(post.call_args.kwargs["data"], {
            "task_name": "每日签到", "reward": "ticket", "cap_token": "provided-valid-token"})

    def test_api_key_sends_new_payload_without_csrf(self):
        signer = rainyun.ApiKeySigner("test-key", lambda _message: None)
        signer.reward, signer.cap_token = "point", "provided-valid-token"
        with patch.object(signer, "_request", return_value={"code": 200}) as request:
            self.assertTrue(signer.do_checkin()[0])
        request.assert_called_once_with("POST", "/user/reward/tasks", {
            "task_name": "每日签到", "reward": "point", "cap_token": "provided-valid-token"})
        self.assertNotIn("X-CSRF-Token", signer.s.headers)

    def test_cap_rejection_is_reported_as_captcha_requirement(self):
        signer = rainyun.Signer("u", "p", lambda _message: None)
        with patch.object(signer, "fetch_csrf", return_value=True), patch.object(
            signer.sess, "post", return_value={"code": 40003, "message": "Cap required"}
        ):
            self.assertEqual(signer.do_checkin(), (False, "需要验证码"))

    def test_old_solver_configuration_never_calls_remote_service(self):
        logs = []
        signer = rainyun.Signer("u", "p", logs.append)
        with patch.object(requests, "post", side_effect=AssertionError("network prohibited")) as post:
            result = signer.solve_captcha({"captcha_api_url": "https://example.invalid",
                                           "captcha_token": "secret"})
        self.assertIsNone(result)
        post.assert_not_called()
        self.assertNotIn("secret", "\n".join(logs))

    def test_user_supplied_legacy_credentials_remain_supported(self):
        signer = rainyun.Signer("u", "p", lambda _message: None)
        self.assertEqual(signer.solve_captcha({"captcha_ticket": "ticket", "captcha_randstr": "rand"}),
                         ("ticket", "rand"))

    def test_tls_verification_keeps_requests_default(self):
        self.assertTrue(rainyun.Session().s.verify)
        self.assertTrue(rainyun.ApiKeySigner("test", lambda _message: None).s.verify)

    def test_status_query_errors_and_missing_task_do_not_mean_unsigned(self):
        for data in ({"code": 403, "message": "denied"},
                     {"code": 200, "data": []}, {"code": 200, "data": None}):
            with self.subTest(data=data), self.assertRaises(rainyun.RainyunError):
                rainyun._signed(data)

    def test_invalid_reward_blocks_all_network_calls(self):
        with patch.object(rainyun, "ApiKeySigner") as constructor:
            result = rainyun.run({"api_key": "key", "sign_reward": "purchase"}, lambda _message: None)
        self.assertFalse(result["ok"])
        constructor.assert_not_called()


class RainyunVerificationTests(RainyunIsolatedTests):
    def test_success_requires_independent_task_readback_and_points_are_separate(self):
        signer = signer_fake()
        result = rainyun._sign_flow("test", signer, {}, lambda _message: None)
        self.assertTrue(result["sign_ok"])
        self.assertTrue(result["sign_verified"])
        self.assertFalse(result["reward_verified"])
        self.assertEqual(result["reward_points_confirmed"], 0)
        self.assertEqual(result["points_delta"], 500)
        self.assertIn("缺少本次签到精确奖励金额回执", result["reward_message"])
        self.assertEqual(signer.check_sign_status.call_count, 2)
        signer.do_checkin.assert_called_once_with()

    def test_success_response_with_unsigned_readback_is_not_completion(self):
        signer = signer_fake(statuses=(False, False))
        result = rainyun._sign_flow("test", signer, {}, lambda _message: None)
        self.assertFalse(result["sign_ok"])
        self.assertFalse(result["reward_verified"])
        self.assertIn("回读仍未完成", result["sign_message"])
        signer.do_checkin.assert_called_once_with()

    def test_other_balance_changes_are_not_attributed_to_this_signin_reward(self):
        for after in (1500, 100, 50):
            with self.subTest(after=after):
                signer = signer_fake(points=(100, after))
                signer.journal_identity = f"balance-case-{after}"
                result = rainyun._sign_flow("test", signer, {}, lambda _: None)
                self.assertTrue(result["sign_ok"])
                self.assertEqual(result["points_delta"], after - 100)
                self.assertEqual(result["reward_points_confirmed"], 0)
                self.assertFalse(result["reward_verified"])
                self.assertIn("奖励到账尚未核验", result["reward_message"])

    def test_account_total_points_in_response_are_not_a_claim_receipt(self):
        signer = rainyun.Signer("u", "p", lambda _: None)
        with patch.object(signer, "get_points", side_effect=[100, 600]), \
                patch.object(signer, "check_sign_status", side_effect=[False, True]), \
                patch.object(signer, "fetch_csrf", return_value=True), \
                patch.object(signer.sess, "post", return_value={"code": 200, "data": {"Points": 600}}):
            result = rainyun._sign_flow("test", signer, {}, lambda _: None)
        self.assertTrue(result["sign_ok"])
        self.assertEqual(result["points_delta"], 500)
        self.assertEqual(result["reward_points_confirmed"], 0)
        self.assertFalse(result["reward_verified"])

    def test_post_timeout_is_read_back_without_replaying_or_using_legacy_credentials(self):
        signer = rainyun.Signer("u", "p", lambda _message: None)
        with patch.object(signer, "get_points", side_effect=[100, 600]), patch.object(
            signer, "check_sign_status", side_effect=[False, True]
        ), patch.object(signer, "fetch_csrf", return_value=True), patch.object(
            signer.sess, "post", side_effect=requests.Timeout("timeout")
        ) as post, patch.object(signer, "sign_with_captcha") as legacy:
            result = rainyun._sign_flow("test", signer, {
                "captcha_ticket": "ticket", "captcha_randstr": "rand"}, lambda _message: None)
        self.assertTrue(result["sign_ok"])
        self.assertTrue(result["write_unknown"])
        post.assert_called_once()
        legacy.assert_not_called()

    def test_readback_failure_preserves_previous_balance_and_pending_result(self):
        signer = signer_fake(statuses=(False, rainyun.RainyunError("query unavailable")),
                             points=(100, requests.Timeout("timeout")))
        result = rainyun._sign_flow("test", signer, {}, lambda _message: None)
        self.assertFalse(result["sign_ok"])
        self.assertFalse(result["sign_verified"])
        self.assertEqual(result["points"], 100)
        self.assertIn("待确认", result["sign_message"])
        self.assertIn("保留最近确认积分", result["reward_message"])

    def test_confirmed_task_survives_reward_readback_failure(self):
        signer = signer_fake(points=(100, requests.Timeout("timeout")))
        result = rainyun._sign_flow("test", signer, {}, lambda _message: None)
        self.assertTrue(result["sign_ok"])
        self.assertFalse(result["reward_verified"])
        self.assertEqual(result["points"], 100)

    def test_already_signed_does_not_submit_or_claim_new_rewards(self):
        signer = signer_fake(statuses=(True,), points=(600,))
        result = rainyun._sign_flow("test", signer, {}, lambda _message: None)
        self.assertTrue(result["sign_ok"])
        self.assertFalse(result["reward_verified"])
        self.assertEqual(result["reward_points_confirmed"], 0)
        signer.do_checkin.assert_not_called()

    def test_pending_sign_is_saved_before_request_and_blocks_another_run(self):
        signer = signer_fake(statuses=(False, False), accepted=False, unknown=True)
        signer.journal_identity = "test-account-1"
        signer.server_day = "2027-01-02"
        def submit():
            journal = rainyun.Journal(signer)
            self.assertEqual(journal.sign("2027-01-02")["state"], "pending")
            return False, "签到结果待确认"
        signer.do_checkin.side_effect = submit
        first = rainyun._sign_flow("test", signer, {}, lambda _: None)
        self.assertTrue(first["sign_pending"])
        following = signer_fake(statuses=(False,), points=(600,))
        following.journal_identity = "test-account-1"
        following.server_day = "2027-01-02"
        second = rainyun._sign_flow("renamed", following, {}, lambda _: None)
        self.assertFalse(second["sign_ok"])
        self.assertTrue(second["sign_pending"])
        self.assertIn("阻止重复提交", second["sign_message"])
        following.do_checkin.assert_not_called()

    def test_success_without_readback_keeps_durable_pending(self):
        signer = signer_fake(statuses=(False, False))
        first = rainyun._sign_flow("test", signer, {}, lambda _: None)
        self.assertTrue(first["sign_pending"])
        following = signer_fake(statuses=(False,), points=(600,))
        rainyun._sign_flow("test", following, {}, lambda _: None)
        following.do_checkin.assert_not_called()

    def test_next_run_confirms_pending_only_by_task_status(self):
        signer = signer_fake(statuses=(False, False), accepted=False, unknown=True)
        rainyun._sign_flow("test", signer, {}, lambda _: None)
        following = signer_fake(statuses=(True,), points=(600,))
        result = rainyun._sign_flow("test", following, {}, lambda _: None)
        self.assertTrue(result["sign_ok"])
        self.assertFalse(result["reward_verified"])
        following.do_checkin.assert_not_called()
        journal = rainyun.Journal(following, "test")
        self.assertEqual(journal.sign(rainyun._task_day(following))["state"], "confirmed")

    def test_known_rejection_releases_guard_but_unknown_business_result_does_not(self):
        rejected = signer_fake(statuses=(False, False), accepted=False)
        rejected.write_rejected = True
        rainyun._sign_flow("test", rejected, {}, lambda _: None)
        self.assertIsNone(rainyun.Journal(rejected, "test").sign(rainyun._task_day(rejected)))
        retried = signer_fake()
        result = rainyun._sign_flow("test", retried, {}, lambda _: None)
        self.assertTrue(result["sign_ok"])
        retried.do_checkin.assert_called_once()

    def test_different_accounts_and_task_days_do_not_share_pending_sign(self):
        first = signer_fake(statuses=(False, False), accepted=False, unknown=True)
        first.journal_identity, first.server_day = "first-account", "2027-01-02"
        rainyun._sign_flow("test", first, {}, lambda _: None)
        other = signer_fake()
        other.journal_identity, other.server_day = "second-account", "2027-01-02"
        self.assertTrue(rainyun._sign_flow("test", other, {}, lambda _: None)["sign_ok"])
        tomorrow = signer_fake()
        tomorrow.journal_identity, tomorrow.server_day = "first-account", "2027-01-03"
        self.assertTrue(rainyun._sign_flow("test", tomorrow, {}, lambda _: None)["sign_ok"])
        self.assertEqual(rainyun.Journal(first).sign("2027-01-02")["state"], "pending")

    def test_server_date_is_converted_to_cst_task_day(self):
        signer = rainyun.ApiKeySigner("test-secret-key", lambda _: None)
        response = Mock()
        response.headers = {"Date": "Fri, 01 Jan 2027 16:30:00 GMT"}
        response.json.return_value = {"code": 200, "data": {"Points": 100, "ID": 123}}
        with patch.object(signer.s, "request", return_value=response):
            signer.get_points()
        self.assertEqual(rainyun._task_day(signer), "2027-01-02")
        username_signer = rainyun.Signer("private-username", "private-password", lambda _: None)
        rainyun._remember_account(username_signer, {"ID": 123})
        self.assertEqual(rainyun.Journal(signer).path, rainyun.Journal(username_signer).path)

    def test_corrupted_journal_fails_closed_before_submission(self):
        signer = signer_fake()
        journal = rainyun.Journal(signer, "test")
        journal.path.write_text("{invalid", encoding="utf-8")
        with self.assertRaisesRegex(rainyun.RainyunError, "停止写入"):
            rainyun._sign_flow("test", signer, {}, lambda _: None)
        signer.do_checkin.assert_not_called()

    def test_withdraw_timeout_is_durable_and_changed_amount_or_target_does_not_replay(self):
        signer = rainyun.Signer("private-user", "private-password", lambda _: None)
        def timed_out(*args, **kwargs):
            pending = rainyun.Journal(signer).pending_withdraw()
            self.assertEqual((pending["points"], pending["target"]), (60000, "alipay"))
            raise requests.Timeout("private-timeout-response")
        with patch.object(signer, "get_points", side_effect=[120000, 60000]), \
                patch.object(signer, "fetch_csrf", return_value=True), \
                patch.object(signer.sess, "post", side_effect=timed_out) as post:
            accepted, amount, message = signer.withdraw({})
        self.assertFalse(accepted)
        self.assertEqual(amount, 60000)
        self.assertTrue(signer.withdraw_details["withdraw_pending"])
        self.assertFalse(signer.withdraw_details["withdraw_verified"])
        self.assertTrue(signer.withdraw_details["withdraw_deduction_verified"])
        post.assert_called_once()
        following = rainyun.Signer("private-user", "new-private-password", lambda _: None)
        with patch.object(following, "get_points", return_value=60000), \
                patch.object(following.sess, "post") as retry:
            result = following.withdraw({"withdraw_points": "all", "withdraw_target": "other-target"})
        retry.assert_not_called()
        self.assertIn("阻止重复提现", result[2])
        stored = "\n".join(path.read_text(encoding="utf-8") for path in self.home.glob("rainyun_*.json"))
        for secret in ("private-user", "private-password", "private-timeout-response"):
            self.assertNotIn(secret, stored)

    def test_accepted_withdraw_and_point_deduction_never_mean_cash_arrived(self):
        signer = rainyun.Signer("u", "p", lambda _: None)
        with patch.object(signer, "get_points", side_effect=[120000, 60000]), \
                patch.object(signer, "fetch_csrf", return_value=True), \
                patch.object(signer.sess, "post", return_value={"code": 200}):
            accepted, _, message = signer.withdraw({})
        self.assertTrue(accepted)
        self.assertFalse(signer.withdraw_details["withdraw_verified"])
        self.assertTrue(signer.withdraw_details["withdraw_pending"])
        self.assertIn("到账尚未核验", message)
        self.assertIsNotNone(rainyun.Journal(signer).pending_withdraw())

    def test_known_withdraw_rejection_releases_guard(self):
        signer = rainyun.Signer("u", "p", lambda _: None)
        with patch.object(signer, "get_points", return_value=120000), \
                patch.object(signer, "fetch_csrf", return_value=True), \
                patch.object(signer.sess, "post", return_value={"code": 10012}):
            accepted, _, message = signer.withdraw({})
        self.assertFalse(accepted)
        self.assertIn("明确拒绝", message)
        self.assertIsNone(rainyun.Journal(signer).pending_withdraw())

    def test_ticket_reward_needs_separate_inventory_verification(self):
        signer = signer_fake(points=(100, 100))
        result = rainyun._sign_flow("test", signer, {"sign_reward": "ticket"}, lambda _message: None)
        self.assertTrue(result["sign_ok"])
        self.assertFalse(result["reward_verified"])
        self.assertIn("券奖励库存尚未核验", result["reward_message"])

    def test_preflight_failure_blocks_sign_submission(self):
        signer = signer_fake(statuses=(rainyun.RainyunError("denied"),), points=(100,))
        result = rainyun._sign_flow("test", signer, {}, lambda _message: None)
        self.assertFalse(result["sign_ok"])
        self.assertEqual(result["points"], 100)
        signer.do_checkin.assert_not_called()


if __name__ == "__main__":
    unittest.main()
