"""Offline QR lifecycle checks: cancellation, stale callbacks and single polling."""
from copy import deepcopy
import base64
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QByteArray, QBuffer, QCoreApplication, QEvent, QIODevice, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QDialog
from app.desktop.amap_login import AmapLoginDialog


def image_data():
    picture = QImage(140, 140, QImage.Format.Format_RGB32)
    picture.fill(Qt.GlobalColor.white)
    raw = QByteArray()
    buffer = QBuffer(raw)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    picture.save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(bytes(raw)).decode()


class DeferredApi:
    def __init__(self):
        self.calls = []
        self.raise_now = False

    def post(self, path, callback=None, *, body=None, error=None, done=None, **_):
        if self.raise_now:
            raise RuntimeError("private-cookie-token-error")
        self.calls.append({"path": path, "body": deepcopy(body), "callback": callback,
                           "error": error, "done": done})

    def reply(self, index, value=None, *, fail=False):
        call = self.calls[index]
        if fail:
            if call["error"]:
                call["error"]("private-cookie-token-error")
        elif call["callback"]:
            call["callback"](deepcopy(value))
        if call["done"]:
            call["done"]()


class AmapLoginDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.dialog = AmapLoginDialog(self.api)

    def tearDown(self):
        self.dialog.reject()
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def created(self, identifier="attempt-one", **changes):
        return {"ok": True, "stage": "waiting_scan", "login_id": identifier,
                "img": image_data(), "expires_in": 300, "poll_interval": 3, **changes}

    def start(self):
        self.dialog.start()
        self.api.reply(len(self.api.calls) - 1, self.created())

    def test_constructor_is_local_and_start_requests_only_official_qr(self):
        self.assertEqual(self.api.calls, [])
        self.dialog.start()
        self.assertEqual(self.api.calls[0]["path"], "/amap/api/login/start")
        self.assertEqual(self.api.calls[0]["body"], {})
        self.api.reply(0, self.created())
        self.assertEqual(self.dialog._login_id, "attempt-one")
        self.assertTrue(self.dialog.timer.isActive())
        self.assertEqual(self.dialog.timer.interval(), 3000)
        self.assertFalse(self.dialog.picture.pixmap().isNull())
        self.assertIn("高德地图", self.dialog.message.text())
        self.assertEqual(self.dialog.message.textFormat(), Qt.TextFormat.PlainText)

    def test_only_one_poll_can_be_pending_and_confirmed_connection_signals_once(self):
        connected = []
        self.dialog.connected.connect(lambda: connected.append(True))
        self.start()
        self.dialog.poll()
        self.dialog.poll()
        self.assertEqual(len(self.api.calls), 2)
        self.assertEqual(self.api.calls[1]["body"], {"login_id": "attempt-one"})
        self.api.reply(1, {"ok": True, "stage": "waiting_confirm", "login_id": "attempt-one"})
        self.assertIn("手机上确认", self.dialog.message.text())
        self.assertEqual(connected, [])
        self.dialog.poll()
        self.api.reply(2, {"ok": True, "stage": "connected", "login_id": "attempt-one"})
        self.assertEqual(connected, [True])
        self.assertEqual(self.dialog.result(), QDialog.DialogCode.Accepted)
        self.assertFalse(self.dialog.timer.isActive())
        self.assertFalse(any(call["path"].endswith("cancel") for call in self.api.calls))

    def test_refresh_waits_for_cancel_before_requesting_new_qr(self):
        self.start()
        self.dialog.start()
        self.assertEqual([call["path"].split("/")[-1] for call in self.api.calls], ["start", "cancel"])
        self.api.reply(1, {"ok": True})
        self.assertEqual(self.api.calls[2]["path"], "/amap/api/login/start")
        self.api.reply(2, self.created("attempt-two"))
        self.assertEqual(self.dialog._login_id, "attempt-two")

    def test_cancel_failure_does_not_start_new_qr_and_can_be_retried(self):
        self.start()
        self.dialog.start()
        self.api.reply(1, fail=True)
        self.assertEqual(len(self.api.calls), 2)
        self.assertEqual(self.dialog._login_id, "attempt-one")
        self.assertNotIn("private", self.dialog.message.text())
        self.dialog.start()
        self.assertEqual(self.api.calls[2]["path"], "/amap/api/login/cancel")

    def test_close_cancels_active_attempt_once_and_stops_timer(self):
        self.start()
        self.dialog.reject()
        self.dialog.cleanup()
        self.assertEqual([call["path"].split("/")[-1] for call in self.api.calls], ["start", "cancel"])
        self.assertEqual(self.api.calls[-1]["body"], {"login_id": "attempt-one"})
        self.assertFalse(self.dialog.timer.isActive())
        self.dialog.poll()
        self.assertEqual(len(self.api.calls), 2)

    def test_late_create_after_close_is_cancelled_without_showing_or_connecting(self):
        connected = []
        self.dialog.connected.connect(lambda: connected.append(True))
        self.dialog.start()
        self.dialog.reject()
        self.api.reply(0, self.created())
        self.assertEqual(self.api.calls[-1]["path"], "/amap/api/login/cancel")
        self.assertEqual(self.dialog._login_id, "")
        self.assertFalse(self.dialog.timer.isActive())
        self.assertEqual(connected, [])

    def test_stale_create_cannot_overwrite_a_newer_qr(self):
        self.dialog.start()
        self.dialog.start()
        self.api.reply(1, self.created("attempt-two"))
        self.api.reply(0, self.created("attempt-one"))
        self.assertEqual(self.dialog._login_id, "attempt-two")
        self.assertEqual(self.api.calls[-1]["body"], {"login_id": "attempt-one"})
        self.assertFalse(self.dialog._pending)

    def test_local_expiry_stops_and_cancels_without_another_poll(self):
        self.start()
        with patch("app.desktop.amap_login.time.monotonic", return_value=self.dialog._expires_at + 1):
            self.dialog.poll()
        self.assertEqual(self.api.calls[-1]["path"], "/amap/api/login/cancel")
        self.assertEqual(self.dialog._stage, "expired")
        self.assertFalse(self.dialog.timer.isActive())

    def test_invalid_image_or_remote_url_is_never_loaded(self):
        self.dialog.start()
        self.api.reply(0, self.created(img="https://example.invalid/private-token"))
        self.assertEqual(self.dialog._stage, "failed")
        self.assertFalse(self.dialog.timer.isActive())
        self.assertNotIn("private-token", self.dialog.message.text())
        self.assertEqual(self.api.calls[-1]["path"], "/amap/api/login/cancel")

    def test_wrong_attempt_connected_response_is_not_accepted(self):
        connected = []
        self.dialog.connected.connect(lambda: connected.append(True))
        self.start()
        self.dialog.poll()
        self.api.reply(1, {"ok": True, "stage": "connected", "login_id": "different"})
        self.assertEqual(connected, [])
        self.assertEqual(self.dialog._stage, "failed")

    def test_connected_without_attempt_identity_is_not_accepted(self):
        connected = []
        self.dialog.connected.connect(lambda: connected.append(True))
        self.start()
        self.dialog.poll()
        self.api.reply(1, {"ok": True, "stage": "connected"})
        self.assertEqual(connected, [])
        self.assertEqual(self.dialog._stage, "failed")

    def test_failed_response_and_exceptions_do_not_display_raw_credentials(self):
        self.dialog.start()
        self.api.reply(0, {"ok": False, "error": "private-cookie-token-error"})
        self.assertEqual(self.dialog._stage, "failed")
        self.assertNotIn("private", self.dialog.message.text())
        self.api.raise_now = True
        self.dialog.start()
        self.assertFalse(self.dialog._pending)
        self.assertNotIn("private", self.dialog.message.text())


if __name__ == "__main__":
    unittest.main()
