"""Offline login lifecycle, encrypted persistence and account isolation tests."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.amap import login
from modules.amap.activity import AmapError

UID = "synthetic-user-4321"
TOKEN = "synthetic-session-secret-value"
QR_ID = "synthetic-private-qr-id"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nsynthetic-image").decode()


def storage():
    return {"cookies": [
        {"name": "sessionid", "value": TOKEN, "domain": "www.amap.com", "path": "/",
         "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"},
        {"name": "scope-test", "value": "synthetic-domain-cookie", "domain": ".amap.com", "path": "/ws",
         "expires": -1, "httpOnly": False, "secure": True, "sameSite": "Lax"}],
        "origins": [{"origin": login.ORIGIN, "localStorage": [
            {"name": "login_sdk_sessionid", "value": json.dumps(TOKEN)}]}]}


def qr():
    return {"code": 1, "qrcode": {"id": QR_ID, "img": PNG, "timeout": 300}}


def profile(uid=UID):
    return {"uid": uid, "nickname": "张三", "mobile": "13800138000", "avatar": "private-avatar"}


def web_session(uid=UID, key="uid"):
    return {"status": 1, "info": {key: uid}}


class Runtime:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def call(self, method, params=None, storage=None):
        self.calls.append((method, params, storage))
        if not self.answers:
            raise AssertionError("Unexpected SDK action")
        expected, answer = self.answers.pop(0)
        assert method == expected, (method, expected)
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        result = answer if answer.get("ok") is False else {"ok": True, "data": answer}
        return {"result": result, "storage": globals()["storage"]()}


def protect(data):
    return bytes(b ^ 173 for b in data)


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "session.dat"
        self.store = login.SessionStore(self.path, protect=protect, unprotect=protect)
        self.clock = [1000.0]

    def client(self, *answers):
        self.runtime = Runtime(*answers)
        return login.LoginClient(store=self.store, runtime=self.runtime, clock=lambda: self.clock[0])

    def assert_private(self, value, *, allow_image=False):
        text = json.dumps(value, ensure_ascii=False)
        for secret in (UID, TOKEN, QR_ID, "13800138000", "张三", "private-avatar"):
            self.assertNotIn(secret, text)
        if not allow_image:
            self.assertNotIn(PNG, text)

    def saved(self):
        value = {"version": 1, "uid": UID, "storage": storage(),
                 "verified_at": "2026-12-03T00:00:00+08:00",
                 "profile": {"nickname": "张***", "mobile": "138****8000"}}
        self.store.save(value)
        return value

    def successful_client(self):
        return self.client(("getQrcode", qr()),
                           ("qrcodeScan", {"code": 1, "qrcode": {"status": 1}}),
                           ("qrcodeLogin", {"code": 1, "sessionid": TOKEN, "profile": profile()}),
                           ("checkLogin", {"code": 1, "uid": UID}),
                           ("getUserProfile", {"code": 1, "profile": profile()}),
                           ("checkWebSession", web_session()))

    def test_start_normalizes_qr_without_persisting_challenge_or_identity(self):
        client = self.client(("getQrcode", qr()))
        value = client.start()
        self.assertEqual(value["stage"], "waiting_scan")
        self.assertEqual(value["img"], "data:image/png;base64," + PNG)
        self.assertEqual(value["expires_in"], 300)
        self.assertEqual(value["poll_interval"], 3)
        self.assertRegex(value["login_id"], r"^[0-9a-f]{32}$")
        self.assert_private(value, allow_image=True)
        self.assertFalse(self.path.exists())

    def test_poll_throttles_and_only_reads_scan_until_scanned(self):
        client = self.client(("getQrcode", qr()),
                             ("qrcodeScan", {"code": 1, "qrcode": {"status": 0}}))
        token = client.start()["login_id"]
        self.assertEqual(client.poll(token)["stage"], "waiting_scan")
        self.assertEqual(client.poll(token)["retry_after"], 3)
        self.assertEqual([v[0] for v in self.runtime.calls], ["getQrcode", "qrcodeScan"])
        self.assertFalse(self.path.exists())

    def test_expiry_and_cancellation_do_not_send_further_requests(self):
        client = self.client(("getQrcode", qr()), ("getQrcode", qr()))
        first = client.start()["login_id"]
        self.clock[0] += 301
        self.assertEqual(client.poll(first)["stage"], "expired")
        second = client.start()["login_id"]
        self.assertEqual(client.cancel(second)["stage"], "cancelled")
        with self.assertRaises(AmapError):
            client.poll(second)
        self.assertEqual(len(self.runtime.calls), 2)

    def test_connected_requires_login_check_and_matching_profile(self):
        client = self.successful_client()
        token = client.start()["login_id"]
        value = client.poll(token)
        self.assertEqual(value["stage"], "connected")
        self.assertTrue(value["is_login"])
        self.assertFalse(value["ugc_verified"])
        self.assertEqual(value["profile"], {"nickname": "张***", "mobile": "138****8000"})
        self.assert_private(value)
        material = client.session_material()
        self.assertEqual(material["uid"], UID)
        self.assertNotIn("sessionid", material)
        self.assertEqual(material["cookies"][0]["domain"], "www.amap.com")
        self.assertEqual(material["cookies"][1]["domain"], ".amap.com")
        self.assertEqual(material["cookies"][1]["path"], "/ws")
        self.assertEqual(len(material["account_key"]), 64)
        raw = self.path.read_bytes()
        self.assertTrue(raw.startswith(login.MAGIC))
        for secret in (UID, TOKEN, QR_ID):
            self.assertNotIn(secret.encode(), raw)
        self.assertNotIn(QR_ID, json.dumps(self.store.read()))

    def test_injected_session_store_keeps_single_account_management_compatible(self):
        self.saved()
        client = login.LoginClient(store=self.store, runtime=Runtime())
        listed = client.accounts()
        self.assertEqual(listed["active_id"], login._account_id(UID))
        self.assertEqual(listed["accounts"][0]["masked_id"], "****4321")
        other_id = login._account_id("another-injected-user")
        with self.assertRaises(AmapError):
            client.activate_account(other_id)
        removed = client.remove_account(login._account_id(UID))
        self.assertTrue(removed["removed_active"])
        self.assertIsNone(self.store.read())

    def test_profile_mismatch_does_not_overwrite_previous_session(self):
        self.saved()
        before = self.path.read_bytes()
        client = self.client(("getQrcode", qr()),
                             ("qrcodeScan", {"code": 1, "qrcode": {"status": 1}}),
                             ("qrcodeLogin", {"code": 1, "profile": profile()}),
                             ("checkLogin", {"code": 1, "uid": UID}),
                             ("getUserProfile", {"code": 1, "profile": profile("different-account")}))
        token = client.start()["login_id"]
        with self.assertRaises(AmapError):
            client.poll(token)
        self.assertEqual(before, self.path.read_bytes())

    def test_check_accepts_sdk_supported_nested_identity_and_profile(self):
        self.saved()
        client = self.client(("checkLogin", {"code": 1, "data": {"userId": UID}}),
                             ("getUserProfile", {"code": 1, "data": profile()}),
                             ("checkWebSession", web_session(key="id")))
        self.assertTrue(client.check()["is_login"])
        self.assertEqual(client.session_material()["uid"], UID)
        self.assertEqual([v[0] for v in self.runtime.calls],
                         ["checkLogin", "getUserProfile", "checkWebSession"])

    def test_conflicting_explicit_check_identities_do_not_replace_session(self):
        self.saved()
        before = self.path.read_bytes()
        client = self.client(("checkLogin", {"code": 1, "uid": UID,
                                               "data": {"userId": "different-account"}}))
        with self.assertRaises(AmapError):
            client.check()
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(len(self.runtime.calls), 1)

    def test_check_without_identity_requires_two_fresh_matching_profiles(self):
        self.saved()
        client = self.client(("checkLogin", {"code": 1}),
                             ("getUserProfile", {"code": 1, "profile": profile()}),
                             ("getUserProfile", {"code": 1, "data": profile()}),
                             ("checkWebSession", web_session()))
        self.assertTrue(client.check()["is_login"])
        self.assertEqual(client.session_material()["uid"], UID)
        self.assertEqual([v[0] for v in self.runtime.calls],
                         ["checkLogin", "getUserProfile", "getUserProfile", "checkWebSession"])

    def test_identity_free_check_rejects_profile_switch_without_overwriting(self):
        self.saved()
        before = self.path.read_bytes()
        client = self.client(("checkLogin", {"code": 1}),
                             ("getUserProfile", {"code": 1, "profile": profile()}),
                             ("getUserProfile", {"code": 1, "profile": profile("different-account")}))
        with self.assertRaises(AmapError):
            client.check()
        self.assertEqual(before, self.path.read_bytes())
        with self.assertRaises(AmapError):
            client.session_material()

    def test_identity_free_check_requires_preexisting_account_binding(self):
        client = self.client(("checkLogin", {"code": 1}))
        with self.assertRaises(AmapError):
            client._verify(storage())
        self.assertEqual(len(self.runtime.calls), 1)
        self.assertFalse(self.path.exists())

    def test_qr_identity_free_check_still_binds_both_profiles_to_scanned_account(self):
        client = self.client(("getQrcode", qr()),
                             ("qrcodeScan", {"code": 1, "qrcode": {"status": 1}}),
                             ("qrcodeLogin", {"code": 1, "sessionid": TOKEN, "profile": profile()}),
                             ("checkLogin", {"code": 1}),
                             ("getUserProfile", {"code": 1, "profile": profile()}),
                             ("getUserProfile", {"code": 1, "profile": profile()}),
                             ("checkWebSession", web_session()))
        token = client.start()["login_id"]
        value = client.poll(token)
        self.assertEqual(value["stage"], "connected")
        self.assert_private(value)
        self.assertEqual(client.session_material()["uid"], UID)

    def test_cancel_during_inflight_login_cannot_replace_saved_account(self):
        self.saved()
        before = self.path.read_bytes()
        client = self.client(("getQrcode", qr()),
                             ("qrcodeScan", {"code": 1, "qrcode": {"status": 1}}),
                             ("qrcodeLogin", {"code": 1, "profile": profile()}),
                             ("checkLogin", lambda: (client.cancel(token), {"code": 1, "uid": UID})[1]),
                             ("getUserProfile", {"code": 1, "profile": profile()}),
                             ("checkWebSession", web_session()))
        token = client.start()["login_id"]
        with self.assertRaises(AmapError):
            client.poll(token)
        self.assertEqual(before, self.path.read_bytes())

    def test_old_account_check_cannot_overwrite_newly_completed_login(self):
        self.saved()
        new_uid = "synthetic-new-account"
        client = self.client(
            ("getQrcode", qr()),
            ("checkLogin", lambda: (client.poll(token), {"code": 1, "uid": UID})[1]),
            ("qrcodeScan", {"code": 1, "qrcode": {"status": 1}}),
            ("qrcodeLogin", {"code": 1, "profile": profile(new_uid)}),
            ("checkLogin", {"code": 1, "uid": new_uid}),
            ("getUserProfile", {"code": 1, "profile": profile(new_uid)}),
            ("checkWebSession", web_session(new_uid)),
            ("getUserProfile", {"code": 1, "profile": profile()}),
            ("checkWebSession", web_session()))
        token = client.start()["login_id"]
        with self.assertRaises(AmapError):
            client.check()
        self.assertEqual(self.store.read()["uid"], new_uid)
        self.assertEqual(client.session_material()["uid"], new_uid)

    def test_restart_requires_live_check_before_exporting_private_material(self):
        self.saved()
        client = self.client(("checkLogin", {"code": 1, "uid": UID}),
                             ("getUserProfile", {"code": 1, "profile": profile()}),
                             ("checkWebSession", web_session()))
        self.assertTrue(client.has_session())
        self.assertEqual(len(self.runtime.calls), 0)
        with self.assertRaises(AmapError):
            client.session_material()
        value = client.check()
        self.assert_private(value)
        self.assertEqual(client.session_material()["uid"], UID)

    def test_web_session_requires_matching_server_identity_and_preserves_saved_account(self):
        answers = [
            {"status": 14, "data": TOKEN},
            {"status": 1, "info": {}},
            web_session("different-account"),
            {"status": 1, "info": {"uid": UID, "id": "different-account"}},
            {"status": 1, "info": {"uid": []}},
            {"ok": False, "code": 0},
            RuntimeError(TOKEN + UID),
        ]
        for answer in answers:
            with self.subTest(answer_type=type(answer).__name__):
                self.saved()
                before = self.path.read_bytes()
                client = self.client(("checkLogin", {"code": 1, "uid": UID}),
                                     ("getUserProfile", {"code": 1, "profile": profile()}),
                                     ("checkWebSession", answer))
                with self.assertRaisesRegex(AmapError, "网页会话未通过校验") as caught:
                    client.check()
                self.assert_private(str(caught.exception))
                self.assertEqual(before, self.path.read_bytes())
                with self.assertRaises(AmapError):
                    client.session_material()

    def test_sdk_success_without_valid_web_session_never_connects(self):
        client = self.client(("getQrcode", qr()),
                             ("qrcodeScan", {"code": 1, "qrcode": {"status": 1}}),
                             ("qrcodeLogin", {"code": 1, "profile": profile()}),
                             ("checkLogin", {"code": 1, "uid": UID}),
                             ("getUserProfile", {"code": 1, "profile": profile()}),
                             ("checkWebSession", {"status": 14}))
        token = client.start()["login_id"]
        with self.assertRaisesRegex(AmapError, "网页会话未通过校验"):
            client.poll(token)
        self.assertFalse(self.path.exists())
        with self.assertRaises(AmapError):
            client.session_material()

    def test_web_session_preserves_real_returned_cookie_scope_in_saved_storage(self):
        class WebCookieRuntime(Runtime):
            def call(self, method, params=None, storage=None):
                response = super().call(method, params=params, storage=storage)
                if method == "checkWebSession":
                    response["storage"]["cookies"].append({
                        "name": "web-cookie", "value": "synthetic-web-secret",
                        "domain": "www.amap.com", "path": "/service",
                        "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"})
                return response
        self.saved()
        runtime = WebCookieRuntime(("checkLogin", {"code": 1, "uid": UID}),
                                   ("getUserProfile", {"code": 1, "profile": profile()}),
                                   ("checkWebSession", web_session()))
        client = login.LoginClient(store=self.store, runtime=runtime, clock=lambda: self.clock[0])
        value = client.check()
        cookie = self.store.read()["storage"]["cookies"][-1]
        self.assertEqual(cookie["name"], "web-cookie")
        self.assertEqual(cookie["domain"], "www.amap.com")
        self.assertEqual(cookie["path"], "/service")
        self.assertNotIn("synthetic-web-secret", json.dumps(value))
        self.assertNotIn(b"synthetic-web-secret", self.path.read_bytes())
        self.assertFalse(value["ugc_verified"])

    def test_expired_account_is_cleared_but_network_failure_preserves_session(self):
        self.saved()
        client = self.client(("checkLogin", {"ok": False, "code": 0}))
        with self.assertRaises(AmapError):
            client.check()
        self.assertTrue(self.path.exists())
        client = self.client(("checkLogin", {"ok": False, "code": 14}))
        self.assertFalse(client.check()["is_login"])
        self.assertFalse(self.path.exists())

    def test_scoped_storage_drops_foreign_origins_and_keeps_domain_exact(self):
        value = storage()
        value["cookies"].append({"name": "foreign", "value": "not-exported", "domain": "example.com", "path": "/"})
        value["origins"].append({"origin": "https://sns.amap.com", "localStorage": [{"name": "login_sdk_sessionid", "value": TOKEN}]})
        value["origins"][0]["localStorage"].append({"name": "unrelated-private", "value": TOKEN})
        value["origins"][0]["localStorage"].append({"name": "amap-uuid", "value": json.dumps("synthetic-uuid")})
        value["origins"][0]["localStorage"].append({"name": "amap-uuid", "value": "duplicate-not-retained"})
        result = login._storage(value)
        self.assertEqual([c["domain"] for c in result["cookies"]], ["www.amap.com", ".amap.com"])
        self.assertEqual(len(result["origins"]), 1)
        self.assertEqual(result["origins"][0]["localStorage"], [
            {"name": "login_sdk_sessionid", "value": json.dumps(TOKEN)},
            {"name": "amap-uuid", "value": json.dumps("synthetic-uuid")}])

    def test_clear_is_local_and_only_removes_amap_session(self):
        self.saved()
        unrelated = self.path.with_name("other-module.txt")
        unrelated.write_text("preserved")
        client = self.client()
        self.assertFalse(client.logout()["is_login"])
        self.assertFalse(self.path.exists())
        self.assertEqual(unrelated.read_text(), "preserved")
        self.assertEqual(self.runtime.calls, [])

    def test_runtime_errors_and_bad_images_do_not_expose_raw_diagnostics(self):
        client = self.client(("getQrcode", RuntimeError(TOKEN + QR_ID)))
        with self.assertRaises(AmapError) as caught:
            client.start()
        self.assert_private(str(caught.exception))
        for image in ("https://example.com/private.png", "data:text/html;base64,abc", "not-base64"):
            with self.subTest(image=image), self.assertRaises(AmapError):
                login.LoginClient._image(image)

    def test_corrupt_store_never_falls_back_to_plaintext(self):
        self.path.write_text(json.dumps({"uid": UID, "sessionid": TOKEN}))
        with self.assertRaises(AmapError) as caught:
            self.store.read()
        self.assert_private(str(caught.exception))

    def test_account_store_imports_legacy_session_once_and_masks_public_identity(self):
        self.saved()
        accounts = login.AccountSessionStore(self.path.parent, legacy_store=self.store)
        listed = accounts.list_accounts()
        account_id = login._account_id(UID)
        self.assertEqual(listed["active_id"], account_id)
        self.assertEqual(len(listed["accounts"]), 1)
        public = listed["accounts"][0]
        self.assertEqual(public["id"], account_id)
        self.assertEqual(public["masked_id"], "****4321")
        self.assertEqual(public["profile"]["nickname"], "张***")
        self.assertEqual(public["profile"]["mobile"], "138****8000")
        self.assertNotIn("uid", public)
        self.assertNotIn(TOKEN, json.dumps(listed))
        self.assertFalse(self.path.exists(), "the imported single-session copy should be removed")
        account_file = self.path.parent / "accounts" / account_id / "session.dat"
        self.assertTrue(account_file.exists())
        self.assertTrue(account_file.read_bytes().startswith(login.MAGIC))
        accounts.clear()
        self.assertEqual(accounts.list_accounts()["accounts"], [])
        self.assertFalse(self.path.exists(), "one-time migration must not resurrect a removed account")

    def test_account_store_keeps_uids_separate_switches_and_replaces_same_uid(self):
        accounts = login.AccountSessionStore(self.path.parent, legacy_store=self.store)
        first = self.saved()
        accounts.save(first)
        second_uid = "another-user-9876"
        second = {**first, "uid": second_uid,
                  "profile": {"nickname": "李***", "mobile": "139****1234"}}
        accounts.save(second)
        listed = accounts.list_accounts()
        self.assertEqual(len(listed["accounts"]), 2)
        self.assertEqual(listed["active_id"], login._account_id(second_uid))
        accounts.activate(login._account_id(UID))
        self.assertEqual(accounts.read()["uid"], UID)
        rotated = {**first, "storage": {**storage(), "cookies": [
            {**storage()["cookies"][0], "value": "rotated-secret"}]}}
        accounts.save(rotated)
        self.assertEqual(len(accounts.list_accounts()["accounts"]), 2)
        self.assertEqual(accounts.read()["storage"]["cookies"][0]["value"],
                         "rotated-secret")
        result = accounts.remove_account(login._account_id(second_uid))
        self.assertFalse(result["removed_active"])
        self.assertEqual(accounts.active_account_id(), login._account_id(UID))
        removed = accounts.remove_account(login._account_id(UID))
        self.assertTrue(removed["removed_active"])
        self.assertEqual(removed["active_id"], "")

    def test_invalid_scan_status_is_failed_without_login_action(self):
        client = self.client(("getQrcode", qr()),
                             ("qrcodeScan", {"code": 1, "qrcode": {"status": []}}))
        token = client.start()["login_id"]
        self.assertEqual(client.poll(token)["stage"], "failed")
        self.assertEqual(len(self.runtime.calls), 2)

    def test_unavailable_encryption_never_writes_session(self):
        store = login.SessionStore(self.path, protect=lambda value: (_ for _ in ()).throw(OSError(TOKEN)))
        with self.assertRaises(AmapError) as caught:
            store.save(self.saved())
        self.assert_private(str(caught.exception))
        # The previously saved file remains byte-for-byte readable.
        self.assertEqual(self.store.read()["uid"], UID)
        self.assertEqual(list(self.path.parent.glob(".amap-session-*")), [])

    def test_sdk_asset_is_retained_at_declared_version(self):
        raw = login.SDK_PATH.read_bytes()
        self.assertGreater(len(raw), 300000)
        self.assertIn(b'wt="1.2.21"', raw)
        self.assertNotIn(TOKEN.encode(), raw)


if __name__ == "__main__":
    unittest.main()
