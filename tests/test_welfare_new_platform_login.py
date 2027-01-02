"""New platform QR entry points, cancellation and unverified activity feedback."""
import base64
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class DeferredAPI:
    def __init__(self):
        self.calls = []

    def request(self, method, path, callback=None, **kwargs):
        self.calls.append({"method": method, "path": path, "callback": callback, **kwargs})

    def get(self, path, callback=None, **kwargs):
        self.request("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self.request("POST", path, callback, **kwargs)

    @staticmethod
    def resolve(call, result):
        if call.get("callback"):
            call["callback"](result)
        if call.get("done"):
            call["done"]()


class NewPlatformLoginUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from app import task_switches
        from modules.welfare import core
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = Path(self.tmp.name)
        for owner, name, value in [
            (core, "HOME", folder), (core, "CONFIG_PATH", folder / "config.json"),
            (core, "STATE_PATH", folder / "state.json"),
            (task_switches, "SWITCHES_PATH", folder / "switches.json"),
        ]:
            guard = patch.object(owner, name, value)
            guard.start()
            self.addCleanup(guard.stop)
        for target in ("requests.sessions.Session.request", "webbrowser.open", "subprocess.Popen"):
            guard = patch(target, side_effect=AssertionError("offline UI test attempted external action"))
            guard.start()
            self.addCleanup(guard.stop)

    def png(self):
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(0xFF000000)
        img.save(buffer, "PNG")
        buffer.close()
        return base64.b64encode(bytes(data)).decode("ascii")

    def dialog(self, platform="telecom"):
        from app.desktop.welfare_login import WelfareQrDialog
        from modules.welfare import login
        api = DeferredAPI()
        info = login.info(platform)
        dialog = WelfareQrDialog(api, platform, info["title"], info["tip"])
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog, api

    def test_telecom_page_exposes_qr_button_and_opens_official_dialog(self):
        from app.desktop.welfare_page import WelfarePage
        from app.desktop.welfare_login import WelfareQrDialog
        from modules.welfare import core
        api = DeferredAPI()
        page = WelfarePage(api)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        page._apply_state(core.state("telecom"))
        self.assertFalse(page.login_button.isHidden())
        self.assertEqual(page.login_button.text(), "官网扫码诊断（中国电信）")
        self.assertIn("扫码登录尚未接通", page.login_hint.text())
        self.assertIn("HTTP 412", page.login_hint.text())
        page.open_login()
        self.assertIsInstance(page._dialog, WelfareQrDialog)
        call = api.calls[-1]
        self.assertEqual(call["path"], "/welfare/api/login/qr-start")
        self.assertEqual(call["body"], {"platform": "telecom"})

    def test_website_confirmation_without_activity_stops_without_saving_success(self):
        dialog, api = self.dialog()
        saved = []
        dialog.saved.connect(saved.append)
        dialog.start()
        api.resolve(api.calls[-1], {"key": "opaque-session", "img": self.png()})
        self.assertTrue(dialog.timer.isActive())
        dialog.poll()
        api.resolve(api.calls[-1], {"stage": "bridge_missing",
            "msg": "已确认中国电信官网，AI奇遇授权尚未完成；未保存官网凭据"})
        self.assertFalse(dialog.timer.isActive())
        self.assertEqual(saved, [])
        self.assertIn("尚未完成", dialog.message.text())
        self.assertFalse(dialog._closed)

    def test_telecom_success_with_empty_config_keeps_dialog_open(self):
        dialog, api = self.dialog()
        saved, failures = [], []
        dialog.saved.connect(saved.append)
        dialog.not_saved.connect(failures.append)
        dialog.start()
        api.resolve(api.calls[-1], {"key": "session", "img": self.png()})
        dialog.poll()
        api.resolve(api.calls[-1], {"stage": "success", "msg": "活动账号已保存"})
        self.assertEqual(api.calls[-1]["path"], "/welfare/api/state")
        self.assertEqual(saved, [])
        self.assertFalse(dialog._closed)
        api.resolve(api.calls[-1], {"platform": "telecom", "config": {"has_sessions": False}})
        self.assertEqual(saved, [])
        self.assertFalse(dialog._closed)
        self.assertFalse(dialog.timer.isActive())
        self.assertIn("保存未确认", failures[-1])

    def test_telecom_success_only_closes_after_config_readback(self):
        dialog, api = self.dialog()
        saved = []
        dialog.saved.connect(saved.append)
        dialog.start()
        api.resolve(api.calls[-1], {"key": "session", "img": self.png()})
        dialog.poll()
        api.resolve(api.calls[-1], {"stage": "success", "msg": "活动账号已保存"})
        state = api.calls[-1]
        before = len(api.calls)
        dialog.poll()
        self.assertEqual(len(api.calls), before)
        api.resolve(state, {"platform": "telecom", "config": {"has_sessions": True}})
        self.assertEqual(saved, ["活动账号已保存"])
        self.assertTrue(dialog._closed)
        self.assertEqual(dialog.key, "")
        self.assertFalse(any(call["path"].endswith("/qr-cancel") for call in api.calls))

    def test_telecom_readback_network_failure_does_not_claim_saved(self):
        dialog, api = self.dialog()
        saved = []
        dialog.saved.connect(saved.append)
        dialog.start()
        api.resolve(api.calls[-1], {"key": "session", "img": self.png()})
        dialog.poll()
        api.resolve(api.calls[-1], {"stage": "success"})
        api.calls[-1]["error"]("service unavailable")
        self.assertEqual(saved, [])
        self.assertFalse(dialog._closed)
        self.assertFalse(dialog.timer.isActive())
        self.assertIn("保存结果未确认", dialog.message.text())

    def test_telecom_late_readback_cannot_close_new_qr_or_closed_dialog(self):
        for action in ("refresh", "close"):
            with self.subTest(action=action):
                dialog, api = self.dialog()
                saved = []
                dialog.saved.connect(saved.append)
                dialog.start()
                api.resolve(api.calls[-1], {"key": "old", "img": self.png()})
                dialog.poll()
                api.resolve(api.calls[-1], {"stage": "success"})
                state = api.calls[-1]
                if action == "refresh":
                    dialog.start()
                    api.resolve(api.calls[-1], {"key": "new", "img": self.png()})
                else:
                    dialog.reject()
                api.resolve(state, {"platform": "telecom", "config": {"has_sessions": True}})
                self.assertEqual(saved, [])
                self.assertEqual(dialog.key, "new" if action == "refresh" else "")
                self.assertEqual(dialog._closed, action == "close")

    def test_telecom_failure_reason_remains_on_page_after_dialog_closed(self):
        from app.desktop.welfare_page import WelfarePage
        from modules.welfare import core
        api = DeferredAPI()
        page = WelfarePage(api)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        page._apply_state(core.state("telecom"))
        page.open_login()
        dialog = page._dialog
        api.resolve(api.calls[-1], {"key": "session", "img": self.png()})
        dialog.poll()
        message = "已确认中国电信官网，AI奇遇授权尚未完成"
        api.resolve(api.calls[-1], {"stage": "bridge_missing", "msg": message})
        dialog.reject()
        self.assertEqual(page.status_label.text(), message)
        self.assertIn("未确认保存", page.save_hint.text())
        self.assertFalse(any(call["path"].endswith("/save") for call in api.calls))

    def test_saving_empty_telecom_form_does_not_imply_account_saved(self):
        from app.desktop.welfare_page import WelfarePage
        from modules.welfare import core
        api = DeferredAPI()
        page = WelfarePage(api)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        page._apply_state(core.state("telecom"))
        page.save_config()
        api.resolve(api.calls[-1], {"ok": True, "config": core.public_config("telecom")})
        self.assertEqual(page.save_hint.text(), "选项已保存；尚未保存电信活动账号")

    def test_closing_before_creation_returns_cancels_late_session(self):
        dialog, api = self.dialog()
        dialog.start()
        created = api.calls[-1]
        dialog.reject()
        api.resolve(created, {"key": "late-session", "img": self.png()})
        self.assertEqual(dialog.key, "")
        self.assertFalse(dialog.timer.isActive())
        self.assertEqual(api.calls[-1]["path"], "/welfare/api/login/qr-cancel")
        self.assertEqual(api.calls[-1]["body"], {"platform": "telecom", "key": "late-session"})

    def test_refresh_cancels_previous_and_ignores_old_success(self):
        dialog, api = self.dialog()
        saved = []
        dialog.saved.connect(saved.append)
        dialog.start()
        api.resolve(api.calls[-1], {"key": "old", "img": self.png()})
        dialog.poll()
        old_poll = api.calls[-1]
        dialog.start()
        self.assertEqual(api.calls[-2]["body"], {"platform": "telecom", "key": "old"})
        api.resolve(api.calls[-1], {"key": "new", "img": self.png()})
        api.resolve(old_poll, {"stage": "success", "msg": "old response"})
        self.assertEqual(dialog.key, "new")
        self.assertEqual(saved, [])
        self.assertTrue(dialog.timer.isActive())

    def test_fast_phone_cancel_stops_polling(self):
        dialog, api = self.dialog("kuaishou")
        dialog.start()
        api.resolve(api.calls[-1], {"key": "session", "img": self.png()})
        dialog.poll()
        api.resolve(api.calls[-1], {"stage": "cancelled", "msg": "已取消登录"})
        self.assertFalse(dialog.timer.isActive())
        self.assertEqual(dialog.message.text(), "已取消登录")


if __name__ == "__main__":
    unittest.main()
