"""Display only server-issued Qishui login QR codes; never run fan tasks."""
from __future__ import annotations

import base64
from datetime import datetime
import json
import re
import time

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QTimer, Qt
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


_STAGES = {"waiting", "scanned", "confirming", "verifying", "success",
           "expired", "cancelled", "error"}
_ACTIVE = {"waiting", "scanned", "confirming", "verifying"}
_SCANNERS = {"qishui": "请使用汽水音乐 App 扫码，确认电脑账号登录。",
             "douyin": "请使用抖音 App 扫码，并按手机提示确认登录。"}
_MESSAGES = {"scanned": "已扫码，请在手机上确认登录。",
             "confirming": "正在等待官方登录确认…",
             "verifying": "正在核验扫码登录会话…",
             "success": "电脑账号登录成功，已保存；手机任务会话仍需另行登录。",
             "expired": "二维码已过期，请刷新二维码后重试。",
             "cancelled": "本次扫码登录已取消，可刷新获取新二维码。",
             "error": "二维码登录未能完成，请刷新重试。"}
_REASONS = {"verification_required": "官方要求安全验证，请按手机提示完成后刷新二维码。",
            "session_unavailable": "会话核验未通过，请重新扫码。",
            "invalid_request": "本次二维码请求无效，请刷新重试。",
            "configuration_required": "请先保存有效的歌手、主播和直播间配置，再重新扫码。",
            "busy": "任务或本地保存正在进行，请结束后重新扫码。",
            "request_failed": "登录请求未能完成，请刷新重试。",
            "invalid_response": "官方登录响应无法确认，请刷新二维码后重试。",
            "invalid_redirect": "官方登录回调未通过检查，请重新扫码。",
            "context_changed": "登录期间配置或会话发生变化，请重新扫码。",
            "save_failed": "会话未能保存到本机，请检查本机服务后重新扫码。"}
_FAILURE_STEPS = {"create": "获取二维码", "poll": "查询扫码结果",
                  "callback": "登录回调", "verify": "会话核验", "save": "本机保存"}
_RECOVERING_MESSAGE = "结果未确认，正在重新核对"
_MAX_POLL_RETRIES = 2
_PNG_PREFIX = "data:image/png;base64,"
_MAX_IMAGE_CHARS = 256 * 1024


def _safe_state(value):
    if not isinstance(value, dict) or type(value.get("ok")) is not bool:
        return None
    stage = value.get("stage")
    if not isinstance(stage, str) or stage not in _STAGES:
        return None
    identifier = value.get("login_id")
    if identifier is not None and (not isinstance(identifier, str)
            or not re.fullmatch(r"[a-f0-9]{32}", identifier)):
        return None
    if stage in _ACTIVE | {"success"} and not identifier:
        return None
    if stage == "success" and (value["ok"] is not True or value.get("session_saved") is not True):
        return None
    if stage in _ACTIVE and value["ok"] is not True:
        return None
    scanner = value.get("scanner")
    if scanner is not None and (not isinstance(scanner, str) or scanner not in _SCANNERS):
        return None
    if "phone_confirmed" in value and type(value["phone_confirmed"]) is not bool:
        return None
    failure_step = value.get("failure_step")
    if failure_step is not None and (not isinstance(failure_step, str)
            or failure_step not in {"", *_FAILURE_STEPS}):
        return None
    expiry = None
    if value.get("expires_at") is not None:
        text = value["expires_at"]
        if not isinstance(text, str) or len(text) > 40:
            return None
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
            expiry = stamp.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return {"ok": value["ok"], "stage": stage, "login_id": identifier,
            "scanner": scanner, "expires_at": expiry,
            "qr_image": value.get("qr_image"), "session_saved": stage == "success",
            "phone_confirmed": value.get("phone_confirmed") is True,
            "failure_step": failure_step or None,
            "reason": value.get("reason") if isinstance(value.get("reason"), str)
                      and value["reason"] in _REASONS else None}


def _qr_pixmap(value):
    if (not isinstance(value, str) or not value.startswith(_PNG_PREFIX)
            or len(value) > _MAX_IMAGE_CHARS):
        return None
    try:
        raw = base64.b64decode(value[len(_PNG_PREFIX):], validate=True)
    except (ValueError, TypeError):
        return None
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    buffer = QBuffer()
    buffer.setData(QByteArray(raw))
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    reader = QImageReader(buffer, b"PNG")
    size = reader.size()
    if not 96 <= size.width() <= 1024 or not 96 <= size.height() <= 1024:
        return None
    image = reader.read()
    if image.isNull():
        return None
    return QPixmap.fromImage(image)


class QishuiQRLoginWidget(QWidget):
    """Own one QR login attempt; the containing dialog must call cleanup()."""
    PREFIX = "/douyin-fans/api/qishui-login/qr"

    def __init__(self, api, parent=None, on_saved=None, *, auto_start=True):
        super().__init__(parent)
        self.api = api
        self.on_saved = on_saved
        self._closed = False
        self._pending = False
        self._generation = 0
        self._login_id = ""
        self._scanner = None
        self._expiry = None
        self._stage = "error"
        self._cancelled_ids = set()
        self._notified_ids = set()
        self._restart_requested = False
        self._poll_retries = 0
        self._recovering_poll = False

        box = QVBoxLayout(self)
        self.message = QLabel("正在获取官方登录二维码…")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.message)
        self.picture = QLabel("尚未取得二维码")
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setFixedSize(280, 280)
        self.picture.setTextFormat(Qt.TextFormat.PlainText)
        self.picture.setStyleSheet("background: #ffffff; color: #303030; border-radius: 4px;")
        box.addWidget(self.picture, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.note = QLabel("此二维码用于电脑账号登录，不能提供手机任务会话。请使用手机号登录来连接任务。")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        box.addWidget(self.note)
        actions = QHBoxLayout()
        self.refresh_button = QPushButton("刷新二维码")
        self.refresh_button.clicked.connect(self.start)
        actions.addWidget(self.refresh_button)
        actions.addStretch()
        box.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)
        if auto_start:
            self.start()
        else:
            self.message.setText("切换到此页后获取电脑账号登录二维码。")
            self._controls()

    def _controls(self):
        self.picture.setVisible(self._stage != "success")
        self.note.setVisible(self._stage != "success")
        self.refresh_button.setVisible(self._stage != "success")
        self.refresh_button.setEnabled(not self._closed and not self._pending
                                       and self._stage != "success")
        self.refresh_button.setText("刷新二维码" if self._stage in _ACTIVE else "重新扫码")

    def _clear_picture(self, text="尚未取得二维码"):
        self.picture.clear()
        self.picture.setText(text)

    def _stop(self, stage, *, message=None):
        self.timer.stop()
        self._recovering_poll = False
        self._stage = stage
        self._clear_picture("登录已保存" if stage == "success" else
                            "二维码已过期" if stage == "expired" else "暂无有效二维码")
        self.message.setText(message or _MESSAGES.get(stage, _MESSAGES["error"]))
        self._controls()

    def _request(self, action, body, handler, *, generation=None):
        serial = self._generation if generation is None else generation
        outcome, finished_already = {}, False
        self._pending = True
        self._controls()

        def active():
            return not self._closed and serial == self._generation

        def received(data):
            if not active():
                if action == "start":
                    self._cancel_late(data)
                return
            if not finished_already and "data" not in outcome:
                outcome["data"] = data

        def failed(error):
            if not active() or finished_already:
                return
            outcome["error"] = True
            if isinstance(error, str) and len(error) <= 8192:
                try:
                    safe = _safe_state(json.loads(error))
                except (ValueError, TypeError, RecursionError):
                    safe = None
                if safe and safe["ok"] is False:
                    outcome["failure"] = safe

        def done():
            nonlocal finished_already
            if finished_already:
                return
            finished_already = True
            if not active():
                if action == "start":
                    self._cancel_late(outcome.get("data"))
                return
            self._pending = False
            self._controls()
            state = (_safe_state(outcome.get("data")) if not outcome.get("error")
                     else outcome.get("failure"))
            if state is None:
                if action == "start":
                    self._cancel_late(outcome.get("data"))
                elif action == "poll" and (outcome.get("error") or "data" not in outcome):
                    self._poll_unconfirmed()
                    return
                self._stop("error")
                return
            handler(state)

        try:
            self.api.post(self.PREFIX + "/" + action, received, body=body, quiet=True,
                          error=failed, done=done)
        except Exception:
            failed(None)
            done()

    def _cancel_late(self, data):
        identifier = data.get("login_id") if isinstance(data, dict) else None
        if isinstance(identifier, str) and re.fullmatch(r"[a-f0-9]{32}", identifier):
            state = _safe_state(data)
            if not state or state["stage"] != "success":
                self._send_cancel(identifier)

    def _poll_unconfirmed(self):
        # A lost local response does not undo a session already saved by the
        # backend. Recheck only this attempt, never an unrelated local status.
        if self._login_id and self._stage in _ACTIVE and self._poll_retries < _MAX_POLL_RETRIES:
            self._poll_retries += 1
            self._recovering_poll = True
            self.message.setText(_RECOVERING_MESSAGE)
            self.timer.start()
            self._controls()
            return
        self._stop("error", message="扫码结果仍未确认，请重新扫码。")

    def _send_cancel(self, identifier, callback=None):
        if identifier in self._cancelled_ids:
            if callback is not None:
                callback(False)
            return
        self._cancelled_ids.add(identifier)
        received, complete = {}, False

        def loaded(data):
            if not complete:
                received["data"] = data

        def failed(_error):
            received["failed"] = True

        def done():
            nonlocal complete
            if complete:
                return
            complete = True
            state = _safe_state(received.get("data")) if not received.get("failed") else None
            success = bool(state and state["ok"] is True and state["login_id"] == identifier
                           and state["stage"] in {"cancelled", "expired"})
            if not success:
                self._cancelled_ids.discard(identifier)
            if callback is not None:
                callback(success)

        try:
            self.api.post(self.PREFIX + "/cancel", loaded, body={"login_id": identifier},
                          quiet=True, error=failed, done=done)
        except Exception:
            failed(None)
            done()

    def start(self):
        if self._closed:
            return
        if self._pending:
            if self._stage == "cancelled":
                self._restart_requested = True
            return
        self._restart_requested = False
        self._poll_retries = 0
        self._recovering_poll = False
        previous = (self._login_id if self._stage != "success"
                    and self._login_id not in self._cancelled_ids else "")
        self.timer.stop()
        self._generation += 1
        generation = self._generation
        self._login_id = ""
        self._scanner, self._expiry = None, None
        self._clear_picture()
        self.message.setText("正在获取官方登录二维码…")
        if previous:
            self._pending = True
            self._controls()
            def cancelled(ok):
                if self._closed or generation != self._generation:
                    return
                self._pending = False
                if not ok:
                    self._login_id = previous
                    self._stage = "waiting"
                    self._stop("error", message="旧二维码未能确认取消，请重试取消后再刷新。")
                    return
                self._begin(generation)
            self._send_cancel(previous, cancelled)
        else:
            self._begin(generation)

    def _begin(self, generation):
        if self._closed or generation != self._generation:
            return
        self._request("start", {}, self._started, generation=generation)

    def _started(self, state):
        if state["stage"] not in _ACTIVE:
            self._apply(state)
            return
        self._login_id = state["login_id"]
        expiry = state["expires_at"]
        if expiry is not None and expiry <= time.time():
            self._stop("expired")
            self._send_cancel(self._login_id)
            return
        picture = _qr_pixmap(state["qr_image"])
        if (state["scanner"] not in _SCANNERS or expiry is None
                or expiry - time.time() > 1800 or picture is None):
            self._stop("error", message="官方二维码或扫码说明无效，请刷新重试。")
            self._send_cancel(self._login_id)
            return
        self._scanner, self._expiry = state["scanner"], expiry
        self.picture.setPixmap(picture.scaled(260, 260, Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.FastTransformation))
        self._apply(state)

    def _apply(self, state):
        self._recovering_poll = False
        if state["stage"] in _ACTIVE and state["login_id"] != self._login_id:
            self._stop("error")
            return
        stage = state["stage"]
        if stage == "success":
            if state["login_id"] != self._login_id:
                self._stop("error")
                return
            self._stop("success")
            identifier = self._login_id
            if identifier not in self._notified_ids:
                self._notified_ids.add(identifier)
                if self.on_saved is not None:
                    try:
                        self.on_saved({"ok": True, "stage": "success", "session_saved": True})
                    except Exception:
                        pass
            return
        if stage not in _ACTIVE:
            message = _REASONS.get(state.get("reason")) if stage == "error" else None
            if stage == "error" and state["phone_confirmed"]:
                step = _FAILURE_STEPS.get(state["failure_step"])
                message = ("手机已确认登录；" + (step + "阶段未完成。" if step else "本机会话尚未确认。")
                           + (message or _MESSAGES["error"]))
            self._stop(stage, message=message)
            return
        if state["scanner"] is not None and state["scanner"] != self._scanner:
            self._stop("error")
            return
        if not self._scanner or not self._expiry:
            self._stop("error")
            return
        self._stage = stage
        self.message.setText(_SCANNERS[self._scanner] if stage == "waiting" else _MESSAGES[stage])
        self.timer.start()
        self._controls()

    def poll(self):
        if self._closed or not self._login_id or self._stage not in _ACTIVE:
            return
        if self._expiry is None or (time.time() >= self._expiry and not self._recovering_poll):
            self._generation += 1
            self._pending = False
            self._stop("expired")
            self._send_cancel(self._login_id)
            return
        if self._pending:
            return
        self._request("poll", {"login_id": self._login_id}, self._apply)

    def cancel(self):
        if (self._closed or not self._login_id or self._stage == "success"
                or self._login_id in self._cancelled_ids):
            return
        identifier = self._login_id
        self._generation += 1
        generation = self._generation
        self._pending = True
        self._stop("cancelled")
        def cancelled(ok):
            if self._closed or generation != self._generation:
                return
            self._pending = False
            self._stop("cancelled" if ok else "error")
            restart = self._restart_requested
            self._restart_requested = False
            if ok and restart:
                self.start()
        self._send_cancel(identifier, cancelled)
        self._controls()

    def pause(self):
        """Cancel QR work when its tab is hidden; start() can resume later."""
        if self._closed:
            return
        self._restart_requested = False
        if (self._login_id and self._stage != "success"
                and self._login_id not in self._cancelled_ids):
            self.cancel()
            return
        if self._pending and self._stage == "cancelled":
            return
        self._generation += 1
        self._pending = False
        if self._stage == "success":
            self.timer.stop()
            return
        self._stop("cancelled")

    def invalidate_saved(self, *, disconnected=False):
        """Keep a past scan distinct from the current local connection."""
        if self._closed or self._stage != "success":
            return
        self._generation += 1
        self._pending = False
        self._login_id = ""
        self._scanner, self._expiry = None, None
        self._poll_retries = 0
        self._stop("error", message=("已退出登录，可以重新扫码。" if disconnected else
            "此前登录已保存，当前状态未确认，可以重新扫码。"))

    def cleanup(self):
        if self._closed:
            return
        identifier = (self._login_id if self._stage != "success"
                      and self._login_id not in self._cancelled_ids else "")
        self._closed = True
        self._restart_requested = False
        self._generation += 1
        self.timer.stop()
        self._login_id = ""
        self._controls()
        if identifier:
            self._send_cancel(identifier)

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)
