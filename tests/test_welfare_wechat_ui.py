"""微信授权的账号选择、迟到回包与本地接口错误处理；全程离线、离屏。"""
import base64
import copy
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class DeferredApi:
    """Explicit delivery lets tests reproduce HTTP response reordering."""

    def __init__(self):
        self.calls = []

    def call(self, method, path, callback=None, **kwargs):
        item = {"method": method, "path": path, "callback": callback, **kwargs}
        self.calls.append(item)

    def get(self, path, callback=None, **kwargs):
        self.call("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self.call("POST", path, callback, **kwargs)

    def requests(self, suffix):
        return [item for item in self.calls if item["path"].endswith(suffix)]

    def resolve(self, item, data):
        if item.get("callback"):
            item["callback"](copy.deepcopy(data))
        if item.get("done"):
            item["done"]()


class OfflineTests(unittest.TestCase):
    def setUp(self):
        from modules.welfare import core
        from app import task_switches

        tmp = tempfile.TemporaryDirectory(prefix="wechat_ui_")
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        for obj, name, value in [
            (core, "HOME", home),
            (core, "CONFIG_PATH", home / "config.json"),
            (core, "STATE_PATH", home / "state.json"),
            (task_switches, "SWITCHES_PATH", home / "switches.json"),
        ]:
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        # Windows asyncio creates its own loopback socketpair for TestClient.
        real_connect = socket.socket.connect

        def local_event_loop_only(sock, address):
            if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
                return real_connect(sock, address)
            raise AssertionError("offline UI test attempted external network")

        guard = patch("socket.socket.connect", new=local_event_loop_only)
        guard.start()
        self.addCleanup(guard.stop)
        for target in ("urllib.request.urlopen", "webbrowser.open", "subprocess.Popen"):
            p = patch(target, side_effect=AssertionError("offline UI test attempted external action"))
            p.start()
            self.addCleanup(p.stop)


class WechatDialogTests(OfflineTests):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        image = QImage(8, 8, QImage.Format.Format_ARGB32)
        image.fill(0xFF000000)
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        buffer.close()
        cls.img = "data:image/png;base64," + base64.b64encode(bytes(data)).decode("ascii")

    def dialog(self, api=None, *, wechat=True, mode=""):
        from app.desktop.welfare_login import WelfareQrDialog

        api = api or DeferredApi()
        extra = {"wechat_mode": mode} if mode else {}
        dialog = WelfareQrDialog(api, "kugou_withdraw", "扫码", "请扫码",
                                 wechat_userid="222" if wechat else "", **extra)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog, api

    def created(self, key):
        return {"key": key, "img": self.img, "msg": "请用微信扫码"}

    def test_closed_dialog_cancels_late_created_session(self):
        dialog, api = self.dialog()
        dialog.start()
        request = api.requests("/wechat/start")[0]
        self.assertEqual(request["body"], {"userid": "222"})
        dialog.reject()
        api.resolve(request, self.created("late-session"))
        self.assertEqual(dialog.key, "")
        self.assertFalse(dialog.timer.isActive())
        self.assertEqual(api.requests("/wechat/cancel")[-1]["body"], {"key": "late-session"})

    def test_late_previous_create_cannot_replace_refreshed_qr(self):
        dialog, api = self.dialog()
        dialog.start()
        old = api.requests("/wechat/start")[-1]
        dialog.start()
        new = api.requests("/wechat/start")[-1]
        api.resolve(new, self.created("new-session"))
        api.resolve(old, self.created("old-session"))
        self.assertEqual(dialog.key, "new-session")
        self.assertTrue(dialog.timer.isActive())
        self.assertEqual(api.requests("/wechat/cancel")[-1]["body"], {"key": "old-session"})

    def test_refresh_cancels_old_qr_and_ignores_its_inflight_success(self):
        dialog, api = self.dialog()
        saved = []
        dialog.saved.connect(saved.append)
        dialog.start()
        api.resolve(api.requests("/wechat/start")[-1], self.created("old-session"))
        dialog.poll()
        poll = api.requests("/wechat/poll")[-1]
        self.assertEqual(poll["params"], {"key": "old-session"})
        dialog.start()
        api.resolve(api.requests("/wechat/start")[-1], self.created("new-session"))
        api.resolve(poll, {"stage": "success", "msg": "旧授权已完成"})
        self.assertEqual(saved, [])
        self.assertEqual(dialog.key, "new-session")
        self.assertFalse(dialog._closed)
        self.assertEqual(api.requests("/wechat/cancel")[-1]["body"], {"key": "old-session"})

    def test_app_qr_keeps_original_protocol_without_wechat_cancellation(self):
        dialog, api = self.dialog(wechat=False)
        dialog.start()
        request = api.requests("/qr-start")[-1]
        self.assertEqual(request["body"], {"platform": "kugou_withdraw"})
        api.resolve(request, self.created("app-key"))
        dialog.poll()
        self.assertEqual(api.requests("/qr-poll")[-1]["params"],
                         {"platform": "kugou_withdraw", "key": "app-key"})
        dialog.reject()
        self.assertEqual(api.requests("/wechat/cancel"), [])

    def test_first_wechat_login_keeps_wechat_protocol_without_userid(self):
        dialog, api = self.dialog(wechat=False, mode="login")
        dialog.start()
        request = api.requests("/wechat/start")[-1]
        self.assertEqual(request["body"], {"mode": "login"})
        api.resolve(request, self.created("new-login-session"))
        dialog.poll()
        self.assertEqual(api.requests("/wechat/poll")[-1]["params"], {"key": "new-login-session"})
        dialog.reject()
        self.assertEqual(api.requests("/wechat/cancel")[-1]["body"], {"key": "new-login-session"})
        self.assertEqual(api.requests("/qr-start"), [])
        self.assertEqual(api.requests("/qr-cancel"), [])

    def test_closed_first_login_cancels_late_create_without_loading_account_list(self):
        dialog, api = self.dialog(wechat=False, mode="login")
        dialog.start()
        pending = api.requests("/wechat/start")[-1]
        dialog.reject()
        api.resolve(pending, self.created("late-login-session"))
        self.assertEqual(api.requests("/wechat/cancel")[-1]["body"], {"key": "late-login-session"})
        self.assertEqual(api.requests("/wechat/accounts"), [])
        self.assertFalse(dialog.timer.isActive())

    def test_main_login_opens_wechat_for_new_account_and_refreshes_after_success(self):
        from modules.welfare import login
        from app.desktop.welfare_page import WelfarePage

        api = DeferredApi()
        page = WelfarePage(api)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        self.addCleanup(page._close_dialog)
        page.current = "kugou_withdraw"
        meta = login.info("kugou_withdraw")
        self.assertEqual(meta["mode"], "wechat")
        self.assertIn("微信", meta["button"])
        page._apply_login(meta)
        self.assertEqual(page.login_button.text(), meta["button"])
        page.open_login()
        self.assertIsNotNone(page._dialog)
        self.assertEqual(api.requests("/wechat/accounts"), [])
        self.assertEqual(api.requests("/wechat/start")[-1]["body"], {"mode": "login"})
        dialog = page._dialog
        saved = []
        dialog.saved.connect(saved.append)
        api.resolve(api.requests("/wechat/start")[-1], self.created("new-account-session"))
        dialog.poll()
        pending = api.requests("/wechat/poll")[-1]
        self.assertEqual(pending["params"], {"key": "new-account-session"})
        result = {"stage": "success", "userid": "333", "has_openid": True, "msg": "已登录新账号，微信授权已保存"}
        api.resolve(pending, result)
        # A duplicated response after the dialog accepted cannot emit saved twice.
        api.resolve(pending, result)
        self.assertEqual(saved, [result["msg"]])
        self.assertEqual(len(api.requests("/state")), 1)
        self.assertEqual(api.requests("/state")[-1]["params"], {"platform": "kugou_withdraw"})
        self.assertEqual(api.requests("/save"), [])
        self.assertEqual(api.requests("/wechat/cancel"), [])
        self.assertFalse(dialog.timer.isActive())

    def test_selected_account_gets_qr_and_success_refreshes_saved_config(self):
        from app.desktop.welfare_page import WelfarePage

        api = DeferredApi()
        page = WelfarePage(api)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        self.addCleanup(page._close_dialog)
        page.current = "kugou_withdraw"
        page._apply_login({"supported": True, "mode": "qr"})
        self.assertFalse(page.wechat_button.isHidden())
        page.open_wechat_auth()
        accounts = [{"userid": "111", "name": "甲"}, {"userid": "222", "name": "乙"}]
        with patch("app.desktop.welfare_page.QInputDialog.getItem", return_value=("乙（222）", True)):
            api.resolve(api.requests("/wechat/accounts")[-1], {"accounts": accounts})
        self.assertEqual(api.requests("/wechat/start")[-1]["body"], {"userid": "222"})
        dialog = page._dialog
        self.assertIn("乙", dialog.tip)
        self.assertIn("222", dialog.tip)
        api.resolve(api.requests("/wechat/start")[-1], self.created("selected-session"))
        dialog.poll()
        api.resolve(api.requests("/wechat/poll")[-1], {"stage": "success", "msg": "授权已保存"})
        self.assertEqual(page.status_label.text(), "授权已保存")
        self.assertEqual(api.requests("/state")[-1]["params"], {"platform": "kugou_withdraw"})
        self.assertEqual(api.requests("/save"), [])
        self.assertEqual(api.requests("/wechat/cancel"), [])

    def test_cancelling_account_choice_does_not_authorize_default_account(self):
        from app.desktop.welfare_page import WelfarePage

        api = DeferredApi()
        page = WelfarePage(api)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        page.current = "kugou_withdraw"
        page.open_wechat_auth()
        accounts = [{"userid": "111", "name": "甲"}, {"userid": "222", "name": "乙"}]
        with patch("app.desktop.welfare_page.QInputDialog.getItem", return_value=("甲（111）", False)):
            api.resolve(api.requests("/wechat/accounts")[-1], {"accounts": accounts})
        self.assertEqual(api.requests("/wechat/start"), [])
        self.assertIsNone(page._dialog)
        self.assertTrue(page.wechat_button.isEnabled())


class WithdrawGuardUiTests(OfflineTests):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def page(self):
        from app.desktop.welfare_page import WelfarePage
        api = DeferredApi()
        page = WelfarePage(api)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        self.addCleanup(page._close_dialog)
        page.current = "kugou_withdraw"
        return page, api

    def waiting_state(self):
        return {
            "platform": "kugou_withdraw", "fields": [], "config": {},
            "platforms": [{"id": "kugou_withdraw", "name": "酷狗概念版提现"}],
            "login": {}, "supports_status": True, "supported_stop": True,
            "running": True, "done": False, "seq": 3,
            "phase": "waiting", "waiting": True, "next_open": "2027-01-02 16:00:00",
            "message": "后台守候中", "summary": {},
            "cached": {"kind": "run", "ok": False, "summary": "此前缺少微信 openid",
                       "accounts": [{"name": "旧号", "ok": False, "error": "旧授权错误"}]},
        }

    def test_returning_to_waiting_task_displays_live_status_over_previous_failure(self):
        page, api = self.page()
        page._apply_state(self.waiting_state(), reset_log=True)
        self.assertTrue(page._running)
        self.assertFalse(page.run_button.isEnabled())
        self.assertFalse(page.stop_button.isHidden())
        self.assertTrue(page.stop_button.isEnabled())
        self.assertIn("后台守候中", page.run_state.text())
        self.assertIn("2027-01-02 16:00:00", page.run_state.text())
        self.assertIn("北京时间", page.run_state.text())
        self.assertNotIn("此前缺少", page.state_title.text())
        self.assertEqual(page.state_tree.topLevelItemCount(), 1)
        self.assertEqual(page.state_tree.topLevelItem(0).text(0), "后台状态")
        self.assertEqual(api.calls, [])
        page.refresh_status()
        self.assertEqual(api.requests("/refresh")[-1]["body"], {"platform": "kugou_withdraw"})

    def test_stop_keeps_task_running_until_backend_confirms_completion(self):
        page, api = self.page()
        page._apply_state(self.waiting_state())
        page.stop_task()
        request = api.requests("/stop")[-1]
        self.assertEqual(request["body"], {"platform": "kugou_withdraw"})
        self.assertTrue(page._running)
        self.assertFalse(page.run_button.isEnabled())
        self.assertFalse(page.stop_button.isEnabled())
        self.assertIn("请求停止", page.run_state.text())
        api.resolve(request, {"ok": True, "running": True, "phase": "stopping", "waiting": False})
        self.assertTrue(page._running)
        self.assertFalse(page.stop_button.isHidden())
        self.assertFalse(page.stop_button.isEnabled())
        self.assertIn("正在停止", page.run_state.text())
        self.assertNotIn("已停止", page.run_state.text())
        page._logs_arrived({"running": False, "done": True, "phase": "stopped",
                            "logs": [], "seq": 3, "summary": {"summary": "已停止后台守候"}},
                           "kugou_withdraw")
        self.assertFalse(page._running)
        self.assertTrue(page.stop_button.isHidden())
        self.assertTrue(page.run_button.isEnabled())
        self.assertEqual(page.run_state.text(), "已停止后台守候")
        self.assertEqual(api.requests("/run"), [])

    def test_stop_response_after_platform_change_does_not_change_current_task(self):
        page, api = self.page()
        page._apply_state(self.waiting_state())
        page.stop_task()
        request = api.requests("/stop")[-1]
        page.current = "kugou_youth"
        page.run_state.setText("当前平台执行中")
        api.resolve(request, {"ok": True, "running": False, "message": "已停止后台守候"})
        self.assertEqual(page.run_state.text(), "当前平台执行中")
        self.assertEqual(page.current, "kugou_youth")

    def test_withdrawal_application_is_distinguished_from_verified_payout(self):
        page, _api = self.page()
        page._render_cached({
            "kind": "run", "summary": "本轮申请结果",
            "accounts": [
                {"name": "受理账号", "ok": True, "status": "accepted", "applied": 1,
                 "success": True, "payout_verified": False},
                {"name": "待申请账号", "ok": False, "status": "pending", "applied": 0,
                 "success": False, "payout_verified": False, "reason": "暂未到开窗时间"},
                {"name": "停止账号", "ok": False, "status": "stopped", "applied": 0,
                 "success": False, "payout_verified": False, "reason": "用户停止守候"},
            ],
        })
        self.assertEqual(page.state_tree.topLevelItemCount(), 3)
        accepted, pending, stopped = [page.state_tree.topLevelItem(i) for i in range(3)]
        self.assertEqual(accepted.text(1), "申请已受理；到账待核验")
        self.assertIn("暂未申请", pending.text(1))
        self.assertIn("暂未到开窗时间", pending.text(1))
        self.assertIn("已停止", stopped.text(1))
        self.assertIn("用户停止守候", stopped.text(1))
        child_labels = [accepted.child(i).text(0) for i in range(accepted.childCount())]
        self.assertIn("提现申请已受理", child_labels)
        self.assertNotIn("提现成功", child_labels)
        for item in (accepted, pending, stopped):
            self.assertNotIn("提现成功", item.text(1))


class WechatRouteTests(OfflineTests):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from modules.welfare import routes

        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.routes = routes

    def test_qr_routes_use_selected_account_and_opaque_session_key(self):
        with patch.object(self.routes.kugou_wechat, "create",
                          return_value={"key": "opaque", "img": "base64", "stage": "waiting"}) as create:
            response = self.client.post("/welfare/api/login/wechat/start", json={"userid": "222"})
        create.assert_called_once_with("222")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["key"], "opaque")
        with patch.object(self.routes.kugou_wechat, "poll", return_value={"stage": "confirm"}) as poll:
            response = self.client.get("/welfare/api/login/wechat/poll", params={"key": "opaque"})
        poll.assert_called_once_with("opaque")
        self.assertEqual(response.json(), {"ok": True, "stage": "confirm"})

    def test_explicit_login_and_auth_modes_reach_matching_backend_flow(self):
        for body, userid, mode in [
            ({"mode": "login"}, "", "login"),
            ({"mode": "auth", "userid": "222"}, "222", "auth"),
        ]:
            with self.subTest(mode=mode), patch.object(
                self.routes.kugou_wechat, "create", return_value={"key": "opaque", "stage": "waiting"}
            ) as create:
                response = self.client.post("/welfare/api/login/wechat/start", json=body)
                self.assertEqual(response.status_code, 200)
                if mode == "login":
                    create.assert_called_once_with(userid, mode=mode)
                else:
                    create.assert_called_once_with(userid)

    def test_invalid_mode_is_rejected_before_any_oauth_request(self):
        for value in ("bind", "admin", "LOGIN", ["login"], {"mode": "login"}):
            with self.subTest(mode=value), patch.object(self.routes.kugou_wechat, "create") as create:
                response = self.client.post("/welfare/api/login/wechat/start", json={"mode": value})
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()["ok"])
                create.assert_not_called()

    def test_unexpected_http_exception_details_do_not_reach_client(self):
        sensitive = "https://api.weixin.qq.com/token?secret=private&openid=private-openid"
        for name, method, path, kwargs in [
            ("accounts", "get", "/welfare/api/login/wechat/accounts", {}),
            ("create", "post", "/welfare/api/login/wechat/start", {"json": {"userid": "222"}}),
            ("poll", "get", "/welfare/api/login/wechat/poll", {"params": {"key": "opaque"}}),
            ("cancel", "post", "/welfare/api/login/wechat/cancel", {"json": {"key": "opaque"}}),
        ]:
            with self.subTest(endpoint=name), patch.object(
                self.routes.kugou_wechat, name, side_effect=RuntimeError(sensitive)
            ):
                response = getattr(self.client, method)(path, **kwargs)
                self.assertEqual(response.status_code, 500)
                self.assertFalse(response.json()["ok"])
                self.assertNotIn("private", response.text)
                self.assertNotIn("api.weixin.qq.com", response.text)


if __name__ == "__main__":
    unittest.main()
