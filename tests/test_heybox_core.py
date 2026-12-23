import json
import io
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import Mock, patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.heybox import core  # noqa: E402
from modules.heybox import native  # noqa: E402
from modules.heybox.native import _daily_nonce_alphabet, sign_native  # noqa: E402


class _FakeAppClient:
    login_result = {
        "status": "ok",
        "result": {
            "profile": {"heybox_id": "12345", "nickname": "tester"},
            "account_detail": {"userid": "12345"},
            "pkey": "new-pkey",
        },
    }

    def __init__(self, session, log=None):
        self.session = session

    def native_raw(self, endpoint, extra=None, body=None):
        return dict(self.login_result)

    def tasks(self):
        return {
            "user": {"userid": "12345", "username": "tester",
                      "level_info": {"exp": 100, "coin": 20}},
            "task_list": [{"title": "每日任务", "tasks": [
                {"title": "签到", "state": "waiting", "report_extra": {"task_id": "sign"}},
                *[{"title": f"任务 {task_id}", "state": "waiting",
                   "report_extra": {"task_id": task_id}}
                  for task_id in core.SHARE_IDS],
            ]}],
        }


class HeyboxAuthTests(unittest.TestCase):
    def setUp(self):
        core._APP_LOGIN.update(stage="idle", expires_at=0.0, phone="",
                               session=None, captcha_app_id="", captcha_for="", msg="",
                               captcha_id="", sent_at=0.0, attempts=0)

    def test_phone_and_captcha_are_validated(self):
        self.assertEqual(core.normalize_phone("13800138000"), "+8613800138000")
        self.assertEqual(core.normalize_phone("+86 13800138000"), "+8613800138000")
        with self.assertRaises(core.HeyboxError):
            core.normalize_phone("not-a-phone")
        with self.assertRaises(core.HeyboxError):
            core.captcha_query({"ticket": "trerror_123", "randstr": "x"})

    def test_app_login_saves_separate_account_and_preserves_web_cookie(self):
        from modules.account_center import cookies as cookie_accounts

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_path = root / "config.json"
            config_path.write_text(json.dumps({"cookie": "pkey=web-old", "heybox_id": "777"}), encoding="utf-8")
            session = dict(core.APP_DEFAULTS)
            session.update({"device_id": "device-1", "x_xhh_tokenid": "token-1", "heybox_id": "-1"})
            core._APP_LOGIN.update(stage="code", phone="+8613800138000",
                                   session=session, expires_at=core.time.time() + 60)
            with patch.object(core, "CONFIG_PATH", config_path), \
                    patch.object(core, "HOME", root / "heybox-home"), \
                    patch.object(cookie_accounts, "STORE_PATH", root / "accounts.json"), \
                    patch.object(core, "AppClient", _FakeAppClient):
                result = core.app_login_verify("13800138000", "123456")
                saved = json.loads(config_path.read_text(encoding="utf-8"))
                credentials = [cookie_accounts.get_credentials(
                    "heybox", item["id"]) for item in
                    cookie_accounts.list_accounts("heybox")["accounts"]]
            self.assertEqual(result["stage"], "success")
            web_account = next(item for item in credentials
                               if item.get("cookie") == "pkey=web-old")
            app_account = next(item for item in credentials
                               if item.get("app_pkey") == "new-pkey")
            self.assertEqual(web_account["heybox_id"], "777")
            self.assertEqual(app_account["app_heybox_id"], "12345")
            self.assertEqual(app_account["app_x_xhh_tokenid"], "token-1")
            self.assertEqual(saved["app_session"]["pkey"], "new-pkey")

    def test_saving_settings_with_blank_secret_fields_keeps_account_credentials(self):
        from modules.account_center import cookies as cookie_accounts

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store_path = root / "accounts.json"
            config_path = root / "heybox-config.json"
            home = root / "heybox"
            with patch.object(cookie_accounts, "STORE_PATH", store_path):
                account = cookie_accounts.create_account(
                    "heybox", "我的账号",
                    {"cookie": "pkey=web-secret", "heybox_id": "12345",
                     "app_pkey": "app-secret",
                     "app_x_xhh_tokenid": "device-secret"})
                cfg = {**core.DEFAULT_CONFIG, "cookie": "", "heybox_id": "12345",
                       "app_session": dict(core.DEFAULT_CONFIG["app_session"]),
                       "sign_enable": False}
                with patch.object(core, "CONFIG_PATH", config_path), \
                        patch.object(core, "HOME", home):
                    core.save_config(cfg)
                saved = cookie_accounts.get_credentials("heybox", account["id"])

        self.assertEqual(saved["cookie"], "pkey=web-secret")
        self.assertEqual(saved["app_pkey"], "app-secret")
        self.assertEqual(saved["app_x_xhh_tokenid"], "device-secret")

    def test_active_account_supplies_its_own_app_identity_and_session(self):
        from modules.account_center import cookies as cookie_accounts

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store_path = root / "accounts.json"
            config_path = root / "heybox-config.json"
            config_path.write_text(json.dumps({
                "cookie": "pkey=legacy-web", "heybox_id": "11111",
                "app_session": {"pkey": "legacy-app",
                                "x_xhh_tokenid": "legacy-token",
                                "heybox_id": "11111"},
            }), encoding="utf-8")
            with patch.object(cookie_accounts, "STORE_PATH", store_path):
                first = cookie_accounts.create_account(
                    "heybox", "第一个账号",
                    {"heybox_id": "11111", "app_pkey": "first-app",
                     "app_x_xhh_tokenid": "first-token",
                     "app_heybox_id": "11111",
                     "app_device_id": "first-device"})
                second = cookie_accounts.create_account(
                    "heybox", "第二个账号",
                    {"heybox_id": "22222", "app_pkey": "second-app",
                     "app_x_xhh_tokenid": "second-token",
                     "app_heybox_id": "22222",
                     "app_device_id": "second-device"})
                cookie_accounts.activate_account("heybox", second["id"])
                with patch.object(core, "CONFIG_PATH", config_path):
                    cfg = core.load_config()
                client = core.HeyboxDaily(cfg, lambda *_: None)._client()

        self.assertTrue(core.app_login_ready(cfg))
        self.assertEqual(cfg["heybox_id"], "22222")
        self.assertEqual(cfg["app_session"]["heybox_id"], "22222")
        self.assertEqual(client.heybox_id, "22222")
        self.assertEqual(client.app_session["pkey"], "second-app")
        self.assertEqual(client.app_session["x_xhh_tokenid"], "second-token")
        self.assertEqual(client.device_id, "second-device")
        self.assertNotEqual(client.app_session["pkey"], "legacy-app")
        self.assertNotEqual(client.app_session["pkey"], "first-app")

    def test_task_account_mismatch_does_not_save_new_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "config.json"
            original = {"cookie": "pkey=web-old", "heybox_id": "777", "marker": "keep"}
            config_path.write_text(json.dumps(original), encoding="utf-8")
            session = dict(core.APP_DEFAULTS)
            session.update({"device_id": "device-1", "x_xhh_tokenid": "token-1", "heybox_id": "-1"})
            core._APP_LOGIN.update(stage="code", phone="+8613800138000",
                                   session=session, expires_at=core.time.time() + 60)
            class WrongAccountClient(_FakeAppClient):
                def tasks(self):
                    result = super().tasks()
                    result["user"]["userid"] = "99999"
                    return result
            with patch.object(core, "CONFIG_PATH", config_path), patch.object(core, "AppClient", WrongAccountClient):
                with self.assertRaises(core.HeyboxError):
                    core.app_login_verify("13800138000", "123456")
            self.assertEqual(json.loads(config_path.read_text(encoding="utf-8")), original)

    def test_send_code_captcha_state_does_not_expose_phone_or_device_token(self):
        class CaptchaClient(_FakeAppClient):
            def native_raw(self, endpoint, extra=None, body=None):
                self.endpoint, self.extra, self.body = endpoint, extra, body
                return {"status": "show_captcha", "result": {"appid": "1234567890"}}
        with patch("modules.heybox.device_token.get_device_token", return_value="secret-device-token"), \
                patch.object(core, "AppClient", CaptchaClient):
            result = core.app_login_send_code("13800138000")
        self.assertEqual(result["stage"], "captcha")
        self.assertEqual(result["captcha_for"], "send")
        self.assertEqual(result["captcha_app_id"], "1234567890")
        self.assertNotIn("13800138000", repr(result))
        self.assertNotIn("secret-device-token", repr(result))

    def test_device_token_failure_is_reported_instead_of_generic_sms_error(self):
        with patch("modules.heybox.device_token.get_device_token",
                   side_effect=RuntimeError("小黑盒设备令牌组件已更新，请升级程序后重试")), \
                patch.object(core, "AppClient") as client:
            with self.assertRaises(core.HeyboxError) as captured:
                core.app_login_send_code("13800138000")
        self.assertIn("设备令牌获取失败", str(captured.exception))
        self.assertIn("组件已更新", str(captured.exception))
        self.assertEqual(core._APP_LOGIN["stage"], "error")
        self.assertIn("组件已更新", core._APP_LOGIN["msg"])
        client.assert_not_called()

    def test_verify_captcha_challenges_do_not_consume_code_attempts(self):
        from modules.account_center import cookies as cookie_accounts

        class ChallengeClient(_FakeAppClient):
            responses = [
                {"status": "show_captcha", "result": {"appid": "1234567890"}},
                {"status": "show_captcha", "result": {"appid": "1234567890"}},
                _FakeAppClient.login_result,
            ]

            def native_raw(self, endpoint, extra=None, body=None):
                return self.responses.pop(0)

        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "config.json"
            config_path.write_text(json.dumps({"cookie": "pkey=web-old"}), encoding="utf-8")
            session = dict(core.APP_DEFAULTS)
            session.update({"device_id": "device-1", "x_xhh_tokenid": "token-1",
                            "heybox_id": "-1"})
            core._APP_LOGIN.update(stage="code", phone="+8613800138000",
                                   session=session, expires_at=core.time.time() + 60)
            with patch.object(core, "CONFIG_PATH", config_path), \
                    patch.object(cookie_accounts, "STORE_PATH",
                                 Path(temp) / "accounts.json"), \
                    patch.object(core, "AppClient", ChallengeClient):
                first = core.app_login_verify("13800138000", "123456")
                self.assertEqual(first["stage"], "captcha")
                self.assertEqual(core._APP_LOGIN["attempts"], 0)
                proof = {"ticket": "ticket-1", "randstr": "rand-1",
                         "captcha_id": first["captcha_id"]}
                second = core.app_login_verify("13800138000", "123456", proof)
                self.assertEqual(second["stage"], "captcha")
                self.assertEqual(core._APP_LOGIN["attempts"], 0)
                self.assertNotEqual(first["captcha_id"], second["captcha_id"])
                proof["captcha_id"] = second["captcha_id"]
                final = core.app_login_verify("13800138000", "123456", proof)

        self.assertEqual(final["stage"], "success")
        self.assertEqual(core._APP_LOGIN["attempts"], 1)

    def test_captcha_proof_cannot_resume_a_different_login_step(self):
        core._APP_LOGIN.update(stage="captcha", captcha_for="send",
                               captcha_id="current-challenge",
                               phone="+8613800138000", expires_at=core.time.time() + 60)
        proof = {"ticket": "ticket-1", "randstr": "rand-1",
                 "captcha_id": "current-challenge"}
        with patch.object(core, "AppClient") as client:
            with self.assertRaises(core.HeyboxError):
                core.app_login_verify("13800138000", "123456", proof)
            core._APP_LOGIN["captcha_for"] = "verify"
            with self.assertRaises(core.HeyboxError):
                core.app_login_send_code("13800138000", proof)
        client.assert_not_called()

    def test_captcha_proof_is_bound_to_current_challenge_and_phone(self):
        session = {**core.APP_DEFAULTS, "x_xhh_tokenid": "device-token"}
        core._APP_LOGIN.update(stage="captcha", captcha_for="send",
                               captcha_id="current-challenge", session=session,
                               phone="+8613800138000", expires_at=core.time.time() + 60)
        with patch.object(core, "AppClient") as client, \
                patch("modules.heybox.device_token.get_device_token") as token:
            for phone, challenge in (("13800138000", "old-challenge"),
                                     ("13900139000", "current-challenge"),
                                     ("13800138000", "")):
                with self.subTest(phone=phone, challenge=challenge):
                    with self.assertRaises(core.HeyboxError):
                        core.app_login_send_code(phone, {
                            "ticket": "ticket-1", "randstr": "rand-1",
                            "captcha_id": challenge,
                        })
            self.assertEqual(core._APP_LOGIN["stage"], "captcha")
            self.assertEqual(core._APP_LOGIN["captcha_id"], "current-challenge")
        client.assert_not_called()
        token.assert_not_called()

    def test_expired_challenge_cannot_send_another_sms(self):
        core._APP_LOGIN.update(stage="captcha", captcha_for="send",
                               captcha_id="expired-challenge",
                               phone="+8613800138000", expires_at=core.time.time() - 1)
        proof = {"ticket": "ticket-1", "randstr": "rand-1",
                 "captcha_id": "expired-challenge"}
        with patch.object(core, "AppClient") as client:
            with self.assertRaises(core.HeyboxError):
                core.app_login_send_code("13800138000", proof)
        client.assert_not_called()

    def test_cancel_discards_challenge_and_session_but_keeps_sms_cooldown(self):
        sent_at = core.time.time() - 15
        core._APP_LOGIN.update(stage="captcha", captcha_for="verify",
                               captcha_id="challenge", phone="+8613800138000",
                               session={"x_xhh_tokenid": "secret-token"},
                               sent_at=sent_at, attempts=2,
                               expires_at=core.time.time() + 60)
        result = core.app_login_cancel()
        self.assertEqual(result["stage"], "idle")
        self.assertEqual(result["captcha_id"], "")
        self.assertEqual(core._APP_LOGIN["phone"], "")
        self.assertIsNone(core._APP_LOGIN["session"])
        self.assertEqual(core._APP_LOGIN["attempts"], 0)
        self.assertEqual(core._APP_LOGIN["sent_at"], sent_at)
        self.assertGreater(result["resend_in"], 0)
        with patch.object(core, "AppClient") as client, \
                patch("modules.heybox.device_token.get_device_token") as token:
            with self.assertRaises(core.HeyboxError):
                core.app_login_send_code("13800138000")
        client.assert_not_called()
        token.assert_not_called()

    def test_cancel_does_not_interrupt_an_active_login_request(self):
        for stage in ("sending", "verifying"):
            with self.subTest(stage=stage):
                core._APP_LOGIN.update(stage=stage, phone="+8613800138000")
                with self.assertRaises(core.HeyboxError):
                    core.app_login_cancel()
                self.assertEqual(core._APP_LOGIN["stage"], stage)
                self.assertEqual(core._APP_LOGIN["phone"], "+8613800138000")

    def test_invalid_login_response_leaves_config_untouched(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "config.json"
            original = {"cookie": "pkey=web-old", "heybox_id": "777", "marker": "keep"}
            config_path.write_text(json.dumps(original), encoding="utf-8")
            session = dict(core.APP_DEFAULTS)
            session.update({"device_id": "device-1", "x_xhh_tokenid": "token-1", "heybox_id": "-1"})
            core._APP_LOGIN.update(stage="code", phone="+8613800138000",
                                   session=session, expires_at=core.time.time() + 60)
            class BadClient(_FakeAppClient):
                login_result = {"status": "ok", "result": {"profile": {"heybox_id": "1"},
                    "account_detail": {"userid": "2"}, "pkey": "new"}}
            with patch.object(core, "CONFIG_PATH", config_path), patch.object(core, "AppClient", BadClient):
                with self.assertRaises(core.HeyboxError):
                    core.app_login_verify("13800138000", "123456")
            self.assertEqual(json.loads(config_path.read_text(encoding="utf-8")), original)

    def test_native_signature_matches_verified_app_vector(self):
        stamp = "1793040000"
        nonce = "QCEy6EpviiXkYJMovJrjpDhjQEqEJRoq"
        alphabet = _daily_nonce_alphabet(stamp)
        choices = iter(alphabet.index(char) for char in nonce)
        signed = sign_native("/account/login_code/", stamp,
                             "offline-recovery-probe-1", "17", "1.3.398",
                             nonce_index_source=lambda _size: next(choices))
        self.assertEqual(signed["_rnd"], "14:8226521A")
        self.assertEqual(signed["hkey"], "BFDB9883")
        self.assertEqual(signed["nonce"], nonce)

    def test_app_web_client_unwraps_result_before_task_parsing(self):
        client = core.AppClient({
            "pkey": "p", "x_xhh_tokenid": "t", "heybox_id": "12345",
            "device_id": "device",
        })
        with patch.object(client, "_send", return_value={"status": "ok", "result": {
            "user": {"userid": "12345"},
            "task_list": [{"title": "每日任务", "tasks": [
                {"state": "waiting", "report_extra": {"task_id": "1"}},
            ]}],
        }}):
            info = core.parse_tasks(client.tasks())
        self.assertEqual(info["userid"], "12345")
        self.assertEqual(info["tasks"][0]["id"], "1")

    def test_native_login_request_assembles_signed_post_and_app_credentials(self):
        client = core.AppClient({
            "pkey": "pkey-secret", "x_xhh_tokenid": "device-token",
            "heybox_id": "12345", "device_id": "device-1",
        })
        response = io.BytesIO(b'{"status":"ok","result":{}}')
        response.__enter__ = lambda: response
        response.__exit__ = lambda *_: None
        signature = {"_time": "1793040000", "nonce": "n" * 32,
                     "hkey": "ABCD1234", "_rnd": "14:1234ABCD"}
        with patch.object(native, "current_native_signature", return_value=signature) as sign, \
                patch.object(core.urllib.request, "urlopen", return_value=response) as urlopen:
            result = client.native_raw(
                "/account/get_login_code/", {"captcha_type": "confirm", "ticket": "ticket-1"},
                {"phone_num": "encrypted-phone"})

        request = urlopen.call_args.args[0]
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        body = urllib.parse.parse_qs(request.data.decode("ascii"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(request.method, "POST")
        self.assertEqual(urllib.parse.urlsplit(request.full_url).path,
                         "/account/get_login_code/")
        self.assertEqual(query["heybox_id"], ["12345"])
        self.assertEqual(query["imei"], ["device-1"])
        self.assertEqual(query["dw"], ["360"])
        self.assertNotIn("netmode", query)
        self.assertEqual(query["captcha_type"], ["confirm"])
        self.assertEqual(query["ticket"], ["ticket-1"])
        self.assertEqual(query["_time"], [signature["_time"]])
        self.assertEqual(query["nonce"], [signature["nonce"]])
        self.assertEqual(body, {"phone_num": ["encrypted-phone"]})
        self.assertEqual(request.get_header("Cookie"),
                         "pkey=pkey-secret; x_xhh_tokenid=device-token")
        self.assertEqual(request.get_header("Content-type"),
                         "application/x-www-form-urlencoded")
        sign.assert_called_once_with("/account/get_login_code/", "device-1",
                                     "12345", "17", "1.3.398")

    def test_report_with_body_uses_post(self):
        client = core.Client("pkey=p", "12345", "device-1")
        response = io.BytesIO(b'{"status":"ok","result":{}}')
        report = {"time": "100", "data": "encrypted", "key": "key", "sid": "sid"}
        with patch.object(core, "encrypt_report", return_value=report), \
                patch.object(core.urllib.request, "urlopen", return_value=response) as urlopen:
            client.report({"event": "share"}, "session-1")

        request = urlopen.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(urllib.parse.parse_qs(request.data.decode("ascii")), {
            "data": ["encrypted"], "key": ["key"], "sid": ["sid"],
        })

    def test_report_encryption_pads_aes_payload_and_round_trips(self):
        aes_key = "00000000499602d2"
        events = [{"action": "share", "name": "长文本" * 20}]
        with patch.object(core.random, "getrandbits", return_value=1234567890):
            payload = core.encrypt_report(events, stamp="1793040000")

        encrypted = core.base64.b64decode(payload["data"])
        self.assertEqual(len(encrypted) % 16, 0)
        cipher = core.Cipher(core.algorithms.AES(aes_key.encode()),
                             core.modes.CBC(b"abcdefghijklmnop"))
        decryptor = cipher.decryptor()
        padded = decryptor.update(encrypted) + decryptor.finalize()
        unpadder = core.padding.PKCS7(128).unpadder()
        compressed = unpadder.update(padded) + unpadder.finalize()
        self.assertEqual(json.loads(core.gzip.decompress(compressed)), {"events": events})


class HeyboxRunTests(unittest.TestCase):
    @staticmethod
    def _tasks(sign_done=False):
        payload = _FakeAppClient({}).tasks()
        payload["task_list"][0]["tasks"][0]["state"] = (
            "finish" if sign_done else "waiting")
        return payload

    @staticmethod
    def _stale_sign_state():
        return {"state": "ok", "signed_date": core._is_today() - 1}

    def test_refresh_confirms_completed_daily_sign_when_date_read_is_stale(self):
        client = Mock()
        client.tasks.return_value = self._tasks(sign_done=True)
        client.sign_state.return_value = self._stale_sign_state()
        daily = core.HeyboxDaily({}, lambda *_: None)
        with patch.object(core, "save_state"):
            result = daily.refresh(client)
        self.assertTrue(result["signed"])
        client.sign.assert_not_called()

    def test_run_does_not_resubmit_completed_daily_sign(self):
        client = Mock()
        client.tasks.return_value = self._tasks(sign_done=True)
        client.sign_state.return_value = self._stale_sign_state()
        daily = core.HeyboxDaily({"share_enable": False}, lambda *_: None)
        with patch.object(daily, "_client", return_value=client), \
                patch.object(core, "save_state"):
            result = daily.run()
        self.assertEqual(result, {"ok": 0, "fail": 0, "skipped": 1})
        client.sign.assert_not_called()

    def test_sign_poll_can_confirm_the_daily_task(self):
        client = Mock()
        client.sign_state.return_value = self._stale_sign_state()
        client.tasks.return_value = self._tasks(sign_done=True)
        daily = core.HeyboxDaily({}, lambda *_: None)
        with patch.object(core.time, "sleep"):
            self.assertTrue(daily._wait_sign(client))
        client.sign.assert_not_called()
        client.tasks.assert_called_once_with()

    def test_final_read_reconciles_late_sign_without_resubmitting(self):
        for sign_error in (None, core.HeyboxError("请求失败")):
            with self.subTest(sign_error=sign_error):
                client = Mock()
                client.tasks.side_effect = [self._tasks(), self._tasks(sign_done=True)]
                client.sign_state.return_value = self._stale_sign_state()
                client.sign.side_effect = sign_error
                daily = core.HeyboxDaily({"share_enable": False}, lambda *_: None)
                with patch.object(daily, "_client", return_value=client), \
                        patch.object(daily, "_wait_sign", return_value=False), \
                        patch.object(daily, "_sleep"), patch.object(core, "save_state"):
                    result = daily.run()
                self.assertEqual(result, {"ok": 1, "fail": 0, "skipped": 0})
                client.sign.assert_called_once_with()

    def test_accepted_sign_is_not_success_without_server_confirmation(self):
        client = Mock()
        client.tasks.return_value = self._tasks()
        client.sign_state.return_value = self._stale_sign_state()
        client.sign.return_value = {"status": "ok"}
        daily = core.HeyboxDaily({"share_enable": False}, lambda *_: None)
        with patch.object(daily, "_client", return_value=client), \
                patch.object(daily, "_wait_sign", return_value=False), \
                patch.object(daily, "_sleep"), patch.object(core, "save_state"):
            result = daily.run()
        self.assertEqual(result, {"ok": 0, "fail": 1, "skipped": 0})
        client.sign.assert_called_once_with()

    def test_failed_final_status_read_preserves_confirmed_task_results(self):
        client = Mock()
        client.tasks.return_value = self._tasks()
        client.sign_state.side_effect = [self._stale_sign_state(),
                                         core.HeyboxError("请求失败")]
        daily = core.HeyboxDaily({"share_enable": False}, lambda *_: None)
        with patch.object(daily, "_client", return_value=client), \
                patch.object(daily, "_wait_sign", return_value=True), \
                patch.object(daily, "_sleep"), patch.object(core, "save_state") as save:
            result = daily.run()
        self.assertEqual(result, {"ok": 1, "fail": 0, "skipped": 0})
        self.assertTrue(save.call_args.args[0]["signed"])
        client.sign.assert_called_once_with()

    def test_task_without_sign_title_cannot_confirm_signing(self):
        client = Mock()
        payload = self._tasks(sign_done=True)
        payload["task_list"][0]["tasks"][0]["title"] = "其他任务"
        client.tasks.return_value = payload
        client.sign_state.return_value = self._stale_sign_state()
        daily = core.HeyboxDaily({}, lambda *_: None)
        with patch.object(core, "save_state"):
            self.assertFalse(daily.refresh(client)["signed"])

    def test_share_tasks_keep_spacing_after_a_failure(self):
        client = Mock()
        client.tasks.return_value = self._tasks()
        client.sign_state.return_value = self._stale_sign_state()
        daily = core.HeyboxDaily({"sign_enable": False, "share_post": False},
                                 lambda *_: None)
        with patch.object(daily, "_client", return_value=client), \
                patch.object(daily, "_do_share", side_effect=core.HeyboxError("请求失败")), \
                patch.object(daily, "_sleep") as sleep, patch.object(core, "save_state"):
            result = daily.run()
        self.assertEqual(result["fail"], 2)
        self.assertEqual(sleep.call_count, 2)

    def test_game_and_review_share_reuse_the_recommendation_response(self):
        client = Mock()

        def web(endpoint, extra=None):
            if endpoint == "/game/all_recommend/v2":
                return {"items": [{"game": {"appid": 123, "h_src": "source"}}]}
            if endpoint == "/bbs/app/link/game/comments":
                return {"links": [{"linkid": "review-1", "userid": 456}]}
            if endpoint == "/game/comment/share_data/":
                return {"comment_detail": {"linkid": "review-1"}}
            raise AssertionError(endpoint)

        client.web.side_effect = web
        daily = core.HeyboxDaily({}, lambda *_: None)
        game = daily._select_share(client, "19")
        review = daily._select_share(client, "31")
        self.assertEqual(game["app_id"], "123")
        self.assertEqual(review, {"src": "game_comment", "link_id": "review-1"})
        self.assertEqual(sum(call.args[0] == "/game/all_recommend/v2"
                             for call in client.web.call_args_list), 1)

    def test_recommendation_rate_limit_has_only_one_delayed_read_retry(self):
        client = Mock()
        rate_error = core.HeyboxError("/game/all_recommend/v2：请求过于频繁，请稍后再试")
        client.web.side_effect = rate_error
        daily = core.HeyboxDaily({}, lambda *_: None)
        with patch.object(core.time, "sleep") as sleep:
            for sid in ("19", "31"):
                with self.assertRaises(core.HeyboxError):
                    daily._select_share(client, sid)
        self.assertEqual(client.web.call_count, 2)
        sleep.assert_called_once_with(core.SHARE_READ_RETRY_DELAY)

    def test_recommendation_recovers_once_and_keeps_the_result(self):
        client = Mock()
        client.web.side_effect = [core.HeyboxError("请求过于频繁，请稍后再试"),
                                  {"appid": 123, "h_src": "source"}]
        daily = core.HeyboxDaily({}, lambda *_: None)
        with patch.object(core.time, "sleep") as sleep:
            first = daily._select_share(client, "19")
            second = daily._select_share(client, "19")
        self.assertEqual(first, second)
        self.assertEqual(client.web.call_count, 2)
        sleep.assert_called_once_with(core.SHARE_READ_RETRY_DELAY)

    def test_other_recommendation_errors_are_cached_without_retry(self):
        client = Mock()
        client.web.side_effect = core.HeyboxError("App 登录已失效")
        daily = core.HeyboxDaily({}, lambda *_: None)
        with patch.object(core.time, "sleep") as sleep:
            for sid in ("19", "31"):
                with self.assertRaises(core.HeyboxError):
                    daily._select_share(client, sid)
        client.web.assert_called_once_with("/game/all_recommend/v2")
        sleep.assert_not_called()

    def test_web_cookie_alone_stops_before_any_task_request(self):
        cfg = {"cookie": "pkey=web-only", "heybox_id": "12345"}
        task = core.Task()
        with patch.object(core.urllib.request, "urlopen") as urlopen:
            task._run(cfg)
        urlopen.assert_not_called()
        self.assertEqual(task.summary["status"], "failed")
        self.assertIn("App 短信登录", task.summary["error"])
        self.assertTrue(task.done)
        self.assertFalse(task.running)
        self.assertFalse(any(line["l"] == "finish" for line in task.logs))
        self.assertNotIn("全部完成", str(task.logs))

    def test_finish_status_distinguishes_partial_and_success(self):
        for failures, expected in ((1, "partial"), (0, "success")):
            with self.subTest(status=expected):
                task = core.Task()
                with patch.object(core.HeyboxDaily, "run",
                                  return_value={"ok": 2, "fail": failures, "skipped": 0}):
                    task._run({})
                self.assertEqual(task.summary["status"], expected)
                self.assertEqual(task.logs[-1]["l"], "warn" if failures else "finish")

    def test_app_session_is_preferred_over_web_cookie(self):
        cfg = {"cookie": "pkey=web-only", "app_session": {
            **core.APP_DEFAULTS, "pkey": "app-key", "x_xhh_tokenid": "app-token",
            "heybox_id": "12345", "device_id": "device-1",
        }}
        client = core.HeyboxDaily(cfg, lambda *_: None)._client()
        self.assertIsInstance(client, core.AppClient)
        self.assertIn("pkey=app-key", client.native_cookie)
        self.assertNotIn("web-only", client.native_cookie)


if __name__ == "__main__":
    unittest.main()
