import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch


SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_checkin import xingchi  # noqa: E402
from modules.ai_checkin import core  # noqa: E402


BASE = "https://api.xingchiapi.com/api/v1"
ACCESS = "private-access-token"
REFRESH = "private-refresh-token"


def response(payload):
    result = MagicMock()
    result.__enter__.return_value.status = 200
    result.__enter__.return_value.read.return_value = json.dumps(payload).encode("utf-8")
    return result


def status_response(**overrides):
    return response({
        "code": 0,
        "data": {
            "enabled": True, "claimed_today": False, "amount": 300,
            "total_count": 0, "total_amount": 0, **overrides,
        },
    })


def http_error(status, payload):
    return urllib.error.HTTPError(
        BASE + "/user/checkin", status, "request rejected", {},
        io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


class XingchiCheckinTests(unittest.TestCase):
    def test_claim_queries_status_then_uses_the_same_authenticated_endpoint(self):
        claim = response({
            "code": 0,
            "data": {
                "amount": 300,
                "status": {"enabled": True, "claimed_today": True},
            },
        })
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[status_response(), claim]) as urlopen:
            result = xingchi.checkin(ACCESS)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "success")
        self.assertIn("300", result["message"])
        requests = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual([request.get_method() for request in requests], ["GET", "POST"])
        for request in requests:
            self.assertEqual(request.full_url.split("?")[0], BASE + "/user/checkin")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + ACCESS)

    def test_already_claimed_does_not_send_another_claim(self):
        with patch("modules.ai_checkin.xingchi._OPENER.open", return_value=status_response(claimed_today=True)) as urlopen:
            result = xingchi.checkin(ACCESS)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "already")
        self.assertEqual(urlopen.call_count, 1)

    def test_disabled_checkin_is_skipped_without_post(self):
        with patch("modules.ai_checkin.xingchi._OPENER.open", return_value=status_response(enabled=False)) as urlopen:
            result = xingchi.checkin(ACCESS)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(urlopen.call_count, 1)

    def test_unknown_status_response_cannot_be_claimed_or_reported_as_success(self):
        for data in ({}, [], None, {"enabled": True}):
            with self.subTest(data=data), patch("modules.ai_checkin.xingchi._OPENER.open", return_value=response({
                "code": 0, "data": data,
            })) as urlopen:
                result = xingchi.checkin(ACCESS)

            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(urlopen.call_count, 1)

    def test_unknown_claim_response_is_failure(self):
        for payload in ({}, {"code": 0, "data": {}}, {"code": 0, "data": {"amount": 300}}):
            with self.subTest(payload=payload), patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
                status_response(), response(payload),
            ]):
                result = xingchi.checkin(ACCESS)

            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "failed")

    def test_business_error_with_http_200_is_not_success(self):
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[status_response(), response({
            "code": 40001, "message": "claim unavailable",
        })]):
            result = xingchi.checkin(ACCESS)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")

    def test_duplicate_claim_reason_is_already_for_business_and_http_errors(self):
        payload = {"code": 409, "reason": "CHECKIN_ALREADY_CLAIMED", "message": "duplicate"}
        for rejected_claim in (response(payload), http_error(409, payload)):
            with self.subTest(rejected_claim=rejected_claim), patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
                status_response(), rejected_claim,
            ]):
                result = xingchi.checkin(ACCESS)

            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "already")

    def test_expired_access_token_refreshes_once_and_persists_rotated_credentials(self):
        on_refresh = MagicMock()
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
            http_error(401, {"code": 401, "message": "expired"}),
            response({"code": 0, "data": {
                "access_token": "rotated-access", "refresh_token": "rotated-refresh", "expires_in": 3600,
            }}),
            status_response(claimed_today=True),
        ]) as urlopen:
            result = xingchi.checkin(ACCESS, REFRESH, on_refresh=on_refresh)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "already")
        self.assertEqual(urlopen.call_count, 3)
        refresh_request = urlopen.call_args_list[1].args[0]
        self.assertEqual(refresh_request.full_url, BASE + "/auth/refresh")
        self.assertEqual(refresh_request.get_method(), "POST")
        self.assertEqual(json.loads(refresh_request.data), {"refresh_token": REFRESH})
        retry_request = urlopen.call_args_list[2].args[0]
        self.assertEqual(retry_request.get_header("Authorization"), "Bearer rotated-access")
        on_refresh.assert_called_once_with("rotated-access", "rotated-refresh")

    def test_refresh_token_alone_can_start_and_continue_with_the_new_access_token(self):
        on_refresh = MagicMock()
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
            response({"code": 0, "data": {
                "access_token": "rotated-access", "refresh_token": "rotated-refresh",
            }}),
            status_response(claimed_today=True),
        ]) as urlopen:
            result = xingchi.checkin("", REFRESH, on_refresh=on_refresh)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "already")
        self.assertEqual(urlopen.call_args_list[0].args[0].full_url, BASE + "/auth/refresh")
        self.assertEqual(urlopen.call_args_list[1].args[0].get_header("Authorization"),
                         "Bearer rotated-access")
        on_refresh.assert_called_once_with("rotated-access", "rotated-refresh")

    def test_unauthorized_without_refresh_token_requires_new_login(self):
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=http_error(401, {
            "code": 401, "message": "expired",
        })) as urlopen:
            result = xingchi.checkin(ACCESS)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(urlopen.call_count, 1)

    def test_redirect_handler_does_not_build_a_request_for_another_origin(self):
        request = urllib.request.Request(
            BASE + "/user/checkin", headers={"Authorization": "Bearer " + ACCESS},
        )
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                redirected = xingchi._NoRedirect().redirect_request(
                    request, io.BytesIO(), code, "redirect", Message(),
                    "https://other-origin.invalid/capture",
                )
                self.assertIsNone(redirected)

    def test_http_redirect_fails_without_forwarding_credentials(self):
        headers = Message()
        headers["Location"] = "https://other-origin.invalid/capture"
        redirect = urllib.error.HTTPError(
            BASE + "/user/checkin", 302, "redirect", headers, io.BytesIO(b""),
        )
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=redirect) as opener:
            result = xingchi.checkin(ACCESS, REFRESH)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(opener.call_count, 1)
        self.assertEqual(opener.call_args.args[0].full_url, BASE + "/user/checkin")
        self.assertNotIn(ACCESS, result["message"])
        self.assertNotIn(REFRESH, result["message"])

    def test_rejected_refresh_does_not_retry_forever_or_replace_credentials(self):
        on_refresh = MagicMock()
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
            http_error(401, {"code": 401}),
            http_error(401, {"code": 401, "message": "refresh expired"}),
        ]) as urlopen:
            result = xingchi.checkin(ACCESS, REFRESH, on_refresh=on_refresh)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(urlopen.call_count, 2)
        on_refresh.assert_not_called()

    def test_rotated_token_save_failure_stops_before_claiming_and_hides_exception(self):
        on_refresh = MagicMock(side_effect=OSError(ACCESS + REFRESH))
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
            http_error(401, {"code": 401}),
            response({"code": 0, "data": {
                "access_token": "rotated-access", "refresh_token": "rotated-refresh",
            }}),
        ]) as urlopen:
            result = xingchi.checkin(ACCESS, REFRESH, on_refresh=on_refresh)

        self.assertFalse(result["ok"])
        self.assertEqual(urlopen.call_count, 2)
        self.assertNotIn(ACCESS, result["message"])
        self.assertNotIn(REFRESH, result["message"])

    def test_claim_timeout_queries_committed_status_without_repeating_post(self):
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
            status_response(), urllib.error.URLError("request timed out"),
            status_response(claimed_today=True),
        ]) as urlopen:
            result = xingchi.checkin(ACCESS)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "success")
        self.assertEqual([call.args[0].get_method() for call in urlopen.call_args_list],
                         ["GET", "POST", "GET"])

    def test_claim_timeout_with_unclaimed_status_is_failure(self):
        with patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
            status_response(), urllib.error.URLError("request timed out"), status_response(),
        ]) as urlopen:
            result = xingchi.checkin(ACCESS)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual([call.args[0].get_method() for call in urlopen.call_args_list],
                         ["GET", "POST", "GET"])

    def test_dry_run_does_not_query_refresh_or_claim(self):
        on_refresh = MagicMock()
        with patch("modules.ai_checkin.xingchi._OPENER.open") as urlopen:
            result = xingchi.checkin(ACCESS, REFRESH, dry=True, on_refresh=on_refresh)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "skipped")
        urlopen.assert_not_called()
        on_refresh.assert_not_called()

    def test_missing_credentials_fail_without_network_even_for_preview(self):
        for dry in (False, True):
            with self.subTest(dry=dry), patch("modules.ai_checkin.xingchi._OPENER.open") as urlopen:
                result = xingchi.checkin("", dry=dry)

            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "failed")
            urlopen.assert_not_called()

    def test_server_and_network_errors_cannot_echo_credentials_into_logs(self):
        leaked_text = ACCESS + " " + REFRESH
        for error in (
            response({"code": 500, "message": leaked_text}),
            urllib.error.URLError(leaked_text),
        ):
            with self.subTest(error=error), patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[error]):
                result = xingchi.checkin(ACCESS, REFRESH)

            self.assertFalse(result["ok"])
            serialized = json.dumps(result)
            self.assertNotIn(ACCESS, serialized)
            self.assertNotIn(REFRESH, serialized)

    def test_core_refresh_persists_both_tokens_and_keeps_latest_other_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "config.json"
            config_path.write_text(json.dumps({
                "config_version": core.DEFAULT_CONFIG["config_version"],
                "platforms": {"doubao": False, "xingchi": True},
                "schedule": {"enabled": False, "time": "09:45"},
                "qoder_token": "keep-other-platform-token",
                "xingchi_token": ACCESS, "xingchi_refresh_token": REFRESH,
            }), encoding="utf-8")
            stale_config = {
                "platforms": {"doubao": True, "xingchi": True},
                "schedule": {"enabled": True, "time": "08:00"},
                "xingchi_token": ACCESS, "xingchi_refresh_token": REFRESH,
            }

            def invoke_refresh(token, refresh_token="", dry=False, on_refresh=None):
                self.assertEqual(token, ACCESS)
                self.assertEqual(refresh_token, REFRESH)
                self.assertFalse(dry)
                on_refresh("rotated-access", "rotated-refresh")
                return {"ok": True, "status": "already", "message": "done"}

            with patch.object(core, "BASE_DIR", Path(temp)), patch.object(core, "CONFIG_PATH", config_path), \
                    patch("modules.ai_checkin.xingchi_accounts.migrate_legacy", return_value=False), \
                    patch("modules.ai_checkin.xingchi_accounts.accounts", return_value=[]), \
                    patch.object(xingchi, "checkin", side_effect=invoke_refresh):
                result = core.run_platform("xingchi", stale_config)
                stored = json.loads(config_path.read_text(encoding="utf-8"))

        self.assertEqual(result["status"], "already")
        self.assertEqual(stored["xingchi_token"], "rotated-access")
        self.assertEqual(stored["xingchi_refresh_token"], "rotated-refresh")
        self.assertEqual(stale_config["xingchi_token"], "rotated-access")
        self.assertEqual(stale_config["xingchi_refresh_token"], "rotated-refresh")
        self.assertEqual(stored["schedule"], {"enabled": False, "time": "09:45"})
        self.assertFalse(stored["platforms"]["doubao"])
        self.assertEqual(stored["qoder_token"], "keep-other-platform-token")

    def test_core_does_not_overwrite_newer_login_imported_during_refresh(self):
        stale_config = {"xingchi_token": ACCESS, "xingchi_refresh_token": REFRESH}
        newer_config = {
            "xingchi_token": "newer-login-access",
            "xingchi_refresh_token": "newer-login-refresh",
        }
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(core, "BASE_DIR", Path(temp)), \
                patch("modules.ai_checkin.xingchi_accounts.migrate_legacy", return_value=False), \
                patch.object(core, "load_config", return_value=newer_config), \
                patch("modules.ai_checkin.xingchi_accounts.accounts", return_value=[]), \
                patch.object(core, "save_config") as save_config, \
                patch("modules.ai_checkin.xingchi._OPENER.open", side_effect=[
                    http_error(401, {"code": 401}),
                    response({"code": 0, "data": {
                        "access_token": "rotated-access", "refresh_token": "rotated-refresh",
                    }}),
                ]) as opener:
            result = core.run_platform("xingchi", stale_config)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(opener.call_count, 2)
        save_config.assert_not_called()
        self.assertEqual(newer_config["xingchi_token"], "newer-login-access")
        self.assertEqual(newer_config["xingchi_refresh_token"], "newer-login-refresh")

    def test_legacy_refresh_stops_when_new_login_is_imported_into_account_manager(self):
        from modules.ai_checkin import xingchi_accounts
        stale_config = {"xingchi_token": ACCESS, "xingchi_refresh_token": REFRESH}
        calls = []

        def invoke(request, *args, **kwargs):
            calls.append(request)
            if len(calls) == 1:
                raise http_error(401, {"code": 401})
            self.assertEqual(len(calls), 2, "stale refresh must stop before a status retry or claim")
            self.assertEqual(request.full_url, BASE + "/auth/refresh")
            xingchi_accounts.upsert({"id": 22, "username": "New login"},
                                    "newer-login-access", "newer-login-refresh")
            return response({"code": 0, "data": {
                "access_token": "rotated-access", "refresh_token": "rotated-refresh",
            }})

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(core, "BASE_DIR", Path(temp)), \
                patch.object(core, "load_config", return_value=dict(stale_config)), \
                patch.object(core, "save_config") as save_config, \
                patch.object(xingchi_accounts, "migrate_legacy", return_value=False), \
                patch.object(xingchi._OPENER, "open", side_effect=invoke):
            result = core.run_platform("xingchi", stale_config)
            rows = xingchi_accounts.accounts()

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(calls), 2)
        save_config.assert_not_called()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["token"], rows[0]["refresh_token"]),
                         ("newer-login-access", "newer-login-refresh"))
        self.assertEqual(stale_config, {"xingchi_token": ACCESS, "xingchi_refresh_token": REFRESH})


if __name__ == "__main__":
    unittest.main()
