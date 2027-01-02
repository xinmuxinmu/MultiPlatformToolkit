"""手机号弹窗和短信路由离线回归；不发送真实短信，不打开设备或浏览器。"""
import os
import socket
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

PHONE = "13800138000"
SECRET = "private-secret-not-for-public-error"


class DeferredAPI:
    def __init__(self):
        self.calls = []

    def post(self, path, callback=None, **kwargs):
        self.calls.append({"path": path, "callback": callback, **kwargs})

    def get(self, path, callback=None, **kwargs):
        self.calls.append({"method": "GET", "path": path, "callback": callback, **kwargs})

    @staticmethod
    def resolve(call, data):
        call["callback"](data)
        if call.get("done"):
            call["done"]()

    @staticmethod
    def reject(call, message=SECRET):
        if call.get("error"):
            call["error"](message)
        if call.get("done"):
            call["done"]()


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    from app import task_switches
    from modules.welfare import core
    for owner, name, value in [(core, "HOME", tmp_path),
        (core, "CONFIG_PATH", tmp_path / "config.json"),
        (core, "STATE_PATH", tmp_path / "state.json"),
        (task_switches, "SWITCHES_PATH", tmp_path / "switches.json")]:
        monkeypatch.setattr(owner, name, value)
    original_connect = socket.socket.connect

    def local_only(sock, address):
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return original_connect(sock, address)
        raise AssertionError("offline SMS test attempted external network")

    monkeypatch.setattr(socket.socket, "connect", local_only)
    for target in ("requests.sessions.Session.request", "urllib.request.urlopen",
                   "webbrowser.open", "subprocess.Popen"):
        monkeypatch.setattr(target, Mock(side_effect=AssertionError("offline SMS test attempted external action")))


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture
def dialog(app):
    from app.desktop.welfare_sms_login import WelfareSmsLoginDialog
    api = DeferredAPI()
    value = WelfareSmsLoginDialog(api, "kuaishou")
    yield value, api
    value.close()
    value.deleteLater()


def code_sent(dialog, *, retry=60, ttl=300):
    value, api = dialog
    value.phone.setText(PHONE)
    value.send()
    api.resolve(api.calls[-1], {"stage": "code_sent", "key": "opaque-key",
                              "expires_in": ttl, "retry_after": retry, "msg": "已发送"})
    return value, api


def test_phone_code_inputs_and_idle_do_not_send_sms(dialog):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLineEdit
    value, api = dialog
    assert api.calls == []
    assert value.phone.maxLength() == 11 and value.code.maxLength() == 8
    assert value.code.echoMode() == QLineEdit.EchoMode.Normal
    assert value.message.textFormat() == Qt.TextFormat.PlainText
    for phone in ("", "12800138000", "abcdefghijk"):
        value.phone.setText(phone)
        value.send()
        assert not value.send_button.isEnabled()
    assert api.calls == []
    value.phone.setText(PHONE)
    assert value.send_button.isEnabled()
    assert not value.confirm_button.isEnabled()


def test_send_is_explicit_single_request_and_cooldown_does_not_resend(dialog):
    value, api = dialog
    value.phone.setText(PHONE)
    value.send()
    value.send()
    assert len(api.calls) == 1
    assert api.calls[0]["body"] == {"platform": "kuaishou", "phone": PHONE}
    api.resolve(api.calls[0], {"stage": "code_sent", "key": "opaque-key", "expires_in": 300, "retry_after": 60})
    for _ in range(3):
        value._tick()
        value.send()
    assert len(api.calls) == 1
    assert not value.phone.isEnabled()
    assert value.code.isEnabled()
    value.code.setText("123456")
    assert value.confirm_button.isEnabled()


@pytest.mark.parametrize("result", [{}, None, {"stage": "success", "key": "opaque-key"},
    {"stage": "code_sent", "key": "opaque-key", "expires_in": float("nan")},
    {"stage": "code_sent", "key": "opaque-key", "expires_in": 0},
    {"stage": "code_sent", "key": "x" * 257, "expires_in": 300}])
def test_malformed_send_result_stops_without_confirm_or_replay(result, dialog):
    value, api = dialog
    value.phone.setText(PHONE)
    value.send()
    api.resolve(api.calls[0], result)
    value.code.setText("123456")
    value.confirm()
    value.send()
    value._tick()
    assert value._terminal
    assert len(api.calls) == 1


def test_expiry_clears_code_and_does_not_send_or_confirm(dialog, monkeypatch):
    value, api = code_sent(dialog)
    value.code.setText("123456")
    monkeypatch.setattr("app.desktop.welfare_sms_login.time.monotonic", lambda: value._expires_at + 1)
    value._tick()
    value.confirm()
    assert value._stage == "expired" and value.code.text() == ""
    assert not value.confirm_button.isEnabled()
    assert len(api.calls) == 1


@pytest.mark.parametrize("phase", ["send", "confirm"])
def test_transport_unknown_stops_without_disclosing_exception_or_replay(phase, dialog):
    value, api = dialog
    if phase == "send":
        value.phone.setText(PHONE)
        value.send()
    else:
        code_sent(dialog)
        value.code.setText("123456")
        value.confirm()
    count = len(api.calls)
    api.reject(api.calls[-1])
    assert value._terminal and not value._pending
    assert SECRET not in value.message.text()
    for _ in range(2):
        value.send()
        value.confirm()
        value._tick()
    assert len(api.calls) == count


def test_verified_saved_success_closes_without_cancelling_saved_session(dialog):
    value, api = code_sent(dialog)
    saved = []
    value.saved.connect(saved.append)
    value.code.setText("123456")
    value.confirm()
    assert api.calls[-1]["body"] == {"platform": "kuaishou", "key": "opaque-key", "code": "123456"}
    api.resolve(api.calls[-1], {"stage": "success", "session_saved": True, "msg": "账号已保存"})
    assert saved == ["账号已保存"]
    assert value._closed and value.key == "" and value.code.text() == ""
    assert not value.timer.isActive()
    assert [call["path"] for call in api.calls] == ["/welfare/api/login/sms-send", "/welfare/api/login/sms-confirm"]


@pytest.mark.parametrize("saved_flag", [None, False, "true", 1])
def test_unverified_success_does_not_emit_saved_or_close(saved_flag, dialog):
    value, api = code_sent(dialog)
    saved = []
    value.saved.connect(saved.append)
    value.code.setText("123456")
    value.confirm()
    api.resolve(api.calls[-1], {"stage": "success", "session_saved": saved_flag})
    assert saved == [] and not value._closed
    assert value._terminal and value.code.text() == ""


def test_late_send_after_close_is_cancelled_and_never_replayed(dialog):
    value, api = dialog
    value.phone.setText(PHONE)
    value.send()
    first = api.calls[-1]
    value.reject()
    api.resolve(first, {"stage": "code_sent", "key": "late-key", "expires_in": 300})
    assert value.key == "" and value._closed
    assert api.calls[-1]["path"] == "/welfare/api/login/sms-cancel"
    assert api.calls[-1]["body"] == {"platform": "kuaishou", "key": "late-key"}
    assert len(api.calls) == 2


def test_late_confirm_after_close_does_not_revive_dialog(dialog):
    value, api = code_sent(dialog)
    saved = []
    value.saved.connect(saved.append)
    value.code.setText("123456")
    value.confirm()
    confirming = api.calls[-1]
    value.reject()
    assert api.calls[-1]["path"] == "/welfare/api/login/sms-cancel"
    api.resolve(confirming, {"stage": "success", "session_saved": True, "msg": "late"})
    assert saved == [] and value._closed
    assert value.key == "" and not value.timer.isActive()
    assert len(api.calls) == 3


@pytest.mark.parametrize("cancel_stage", ["cancelled", "expired"])
def test_resend_waits_for_confirmed_cancel_before_new_sms(cancel_stage, dialog):
    value, api = code_sent(dialog, retry=0)
    value.send()
    cancelling = api.calls[-1]
    assert cancelling["path"] == "/welfare/api/login/sms-cancel"
    assert len(api.calls) == 2 and value._pending
    api.resolve(cancelling, {"stage": cancel_stage})
    assert api.calls[-1]["path"] == "/welfare/api/login/sms-send"
    assert len(api.calls) == 3 and value._pending


def test_resend_cancel_reports_already_saved_closes_without_new_sms(dialog):
    value, api = code_sent(dialog, retry=0)
    saved = []
    value.saved.connect(saved.append)
    value.send()
    api.resolve(api.calls[-1], {"stage": "success", "session_saved": True, "msg": "已保存"})
    assert saved == ["已保存"] and value._closed
    assert len(api.calls) == 2


def test_unknown_cancel_result_prevents_resend(dialog):
    value, api = code_sent(dialog, retry=0)
    value.send()
    api.reject(api.calls[-1])
    assert value._terminal and not value._pending
    assert SECRET not in value.message.text()
    value.send()
    assert len(api.calls) == 2


def test_malformed_cancel_result_stops_safely_without_new_sms(dialog):
    value, api = code_sent(dialog, retry=0)
    value.send()
    api.resolve(api.calls[-1], None)
    assert value._terminal and not value._pending
    assert len(api.calls) == 2


def test_synchronous_cancel_error_stops_resend_without_exposing_details(dialog, monkeypatch):
    value, api = code_sent(dialog, retry=0)
    monkeypatch.setattr(api, "post", Mock(side_effect=RuntimeError(SECRET)))
    value.send()
    assert value._terminal and not value._pending
    assert SECRET not in value.message.text()


@pytest.mark.parametrize("phase", ["send", "confirm", "cancel"])
def test_done_without_result_stops_without_repeating_request(phase, dialog):
    value, api = dialog
    if phase == "send":
        value.phone.setText(PHONE)
        value.send()
    elif phase == "confirm":
        code_sent(dialog)
        value.code.setText("123456")
        value.confirm()
    else:
        code_sent(dialog, retry=0)
        value.send()
    request = api.calls[-1]
    request["done"]()
    assert value._terminal and not value._pending
    count = len(api.calls)
    value.send()
    value.confirm()
    assert len(api.calls) == count


def test_duplicate_cancel_callbacks_cannot_trigger_duplicate_sms(dialog):
    value, api = code_sent(dialog, retry=0)
    value.send()
    cancelling = api.calls[-1]
    api.resolve(cancelling, {"stage": "cancelled"})
    api.resolve(cancelling, {"stage": "cancelled"})
    assert len(api.calls) == 3
    assert api.calls[-1]["path"] == "/welfare/api/login/sms-send"


def test_late_cancel_response_after_close_never_sends_new_sms(dialog):
    value, api = code_sent(dialog, retry=0)
    value.send()
    cancelling = api.calls[-1]
    value.reject()
    count = len(api.calls)
    api.resolve(cancelling, {"stage": "cancelled"})
    assert len(api.calls) == count
    assert value._closed and value.key == ""


def test_duplicate_send_callback_cannot_replace_first_session(dialog):
    value, api = dialog
    value.phone.setText(PHONE)
    value.send()
    sending = api.calls[-1]
    api.resolve(sending, {"stage": "code_sent", "key": "first", "expires_in": 300})
    api.resolve(sending, {"stage": "code_sent", "key": "second", "expires_in": 300})
    assert value.key == "first"


def test_late_success_after_confirm_transport_unknown_cannot_close(dialog):
    value, api = code_sent(dialog)
    saved = []
    value.saved.connect(saved.append)
    value.code.setText("123456")
    value.confirm()
    confirming = api.calls[-1]
    api.reject(confirming)
    api.resolve(confirming, {"stage": "success", "session_saved": True, "msg": "late"})
    assert saved == [] and not value._closed
    assert value._terminal


@pytest.fixture
def page(app, monkeypatch):
    from app.desktop.welfare_page import WelfarePage
    from modules.welfare import core
    # Keep metadata checks independent of real saved credentials.
    monkeypatch.setattr(core, "has_credentials", Mock(return_value=False))
    api = DeferredAPI()
    value = WelfarePage(api)
    yield value, api
    value._close_dialog()
    value.close()
    value.deleteLater()


def test_kuaishou_page_shows_phone_login_and_open_does_not_send_sms(page):
    from app.desktop.welfare_sms_login import WelfareSmsLoginDialog
    from modules.welfare import core
    value, api = page
    value._apply_state(core.state("kuaishou"))
    assert not value.sms_button.isHidden()
    assert value.sms_button.text() == "手机号登录"
    assert value.run_button.text() == "查询账号与余额"
    assert api.calls == []
    value.sms_button.click()
    assert isinstance(value._dialog, WelfareSmsLoginDialog)
    assert value._dialog.platform == "kuaishou"
    assert api.calls == []
    value._dialog.phone.setText(PHONE)
    assert api.calls == []
    value._dialog.send_button.click()
    assert len(api.calls) == 1
    assert api.calls[0]["path"] == "/welfare/api/login/sms-send"


def test_account_validation_labels_reset_when_switching_to_regular_platform(page):
    from modules.welfare import core
    value, _api = page
    for platform, expected, sms in [("kuaishou", "查询账号与余额", True),
                                   ("rainyun", "执行任务", False)]:
        value.current = platform
        value._apply_state(core.state(platform))
        assert value.run_button.text() == expected
        assert (not value.sms_button.isHidden()) is sms
    value.open_sms_login()
    assert value._dialog is None


def test_verified_sms_save_refreshes_page_state_without_reposting_credentials(page):
    from modules.welfare import core
    value, api = page
    value._apply_state(core.state("kuaishou"))
    value.open_sms_login()
    sms = value._dialog
    sms.phone.setText(PHONE)
    sms.send()
    api.resolve(api.calls[-1], {"stage": "code_sent", "key": "opaque", "expires_in": 300, "retry_after": 60})
    sms.code.setText("123456")
    sms.confirm()
    api.resolve(api.calls[-1], {"stage": "success", "session_saved": True, "msg": "核验后已保存"})
    assert value.status_label.text() == "核验后已保存"
    assert api.calls[-1]["path"] == "/welfare/api/state"
    assert api.calls[-1]["params"] == {"platform": "kuaishou"}
    assert not any(call["path"].endswith(("/save", "sms-cancel")) for call in api.calls)


@pytest.fixture
def client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from modules.welfare import routes
    application = FastAPI()
    application.include_router(routes.router)
    with TestClient(application) as value:
        yield value


@pytest.mark.parametrize("name,body,args,result", [
    ("send", {"phone": PHONE}, ("kuaishou", PHONE), {"stage": "code_sent", "key": "opaque", "expires_in": 300}),
    ("confirm", {"key": "opaque", "code": "123456"}, ("kuaishou", "opaque", "123456"), {"stage": "success", "session_saved": True}),
    ("cancel", {"key": "opaque"}, ("kuaishou", "opaque"), {"stage": "cancelled"}),
])
def test_sms_routes_delegate_once_and_use_post_json(name, body, args, result, client, monkeypatch):
    from modules.welfare import login
    delegate = Mock(return_value=result)
    monkeypatch.setattr(login, "sms_" + name, delegate)
    response = client.post("/welfare/api/login/sms-" + name, json={"platform": "kuaishou", **body})
    assert response.status_code == 200 and response.json() == {"ok": True, **result}
    delegate.assert_called_once_with(*args)
    assert client.get("/welfare/api/login/sms-" + name).status_code == 405
    assert delegate.call_count == 1


@pytest.mark.parametrize("name", ["send", "confirm", "cancel"])
def test_sms_route_unexpected_exception_never_returns_secrets_or_retries(name, client, monkeypatch):
    from modules.welfare import login
    delegate = Mock(side_effect=RuntimeError("https://official.invalid/" + SECRET + "?token=" + SECRET))
    monkeypatch.setattr(login, "sms_" + name, delegate)
    response = client.post("/welfare/api/login/sms-" + name, json={"platform": "kuaishou", "phone": PHONE, "key": "opaque", "code": "123456"})
    assert response.status_code == 500 and response.json()["ok"] is False
    assert SECRET not in response.text and "official.invalid" not in response.text
    assert delegate.call_count == 1


@pytest.mark.parametrize("name", ["send", "confirm", "cancel"])
def test_sms_route_rejects_unknown_platform_without_delegate(name, client, monkeypatch):
    from modules.welfare import login
    delegate = Mock()
    monkeypatch.setattr(login, "sms_" + name, delegate)
    response = client.post("/welfare/api/login/sms-" + name, json={"platform": "not-a-platform"})
    assert response.status_code == 400
    delegate.assert_not_called()


@pytest.fixture
def telecom_dialog(app):
    from app.desktop.welfare_sms_login import WelfareSmsLoginDialog
    api = DeferredAPI()
    value = WelfareSmsLoginDialog(api, "telecom")
    yield value, api
    value.close()
    value.deleteLater()


def telecom_code_sent(dialog):
    value, api = dialog
    value.agreement.setChecked(True)
    return code_sent(dialog)


def telecom_confirmed(dialog):
    value, api = telecom_code_sent(dialog)
    value.code.setText("001234")
    value.confirm()
    api.resolve(api.calls[-1], {"stage": "success", "session_saved": True, "msg": "电信活动账号已保存"})
    return value, api


def test_telecom_requires_explicit_consent_and_click_before_sms(telecom_dialog):
    from PySide6.QtCore import Qt
    value, api = telecom_dialog
    assert value.windowTitle() == "电信AI奇遇手机号登录"
    assert "真实账号验证" in value.intro.text()
    assert "官方验证码有效期" in value.intro.text()
    assert "快手" not in value.intro.text()
    assert not value.agreement.isChecked()
    assert "https://m.imusic.cn/imapp/aiyinxieyi" in value.agreement_urls.text()
    assert "https://m.imusic.cn/h5/privacy_policy_page" in value.agreement_urls.text()
    assert value.agreement_urls.textFormat() == Qt.TextFormat.PlainText
    assert value.agreement_urls.textInteractionFlags() == Qt.TextInteractionFlag.TextSelectableByMouse
    assert not value.agreement_urls.openExternalLinks()
    value.phone.setText(PHONE)
    assert not value.send_button.isEnabled()
    value.send()
    assert api.calls == []
    value.agreement.setChecked(True)
    assert value.send_button.isEnabled() and api.calls == []
    value.send_button.click()
    value.send()
    assert len(api.calls) == 1
    assert api.calls[0]["body"] == {"platform": "telecom", "phone": PHONE, "agreed": True}


@pytest.mark.parametrize("failure", ["official_rejection", "invalid_ttl", "network", "done_only"])
def test_telecom_send_failure_is_retained_without_duplicate_signals_or_replay(failure, telecom_dialog):
    value, api = telecom_dialog
    errors = []
    value.not_saved.connect(errors.append)
    value.phone.setText(PHONE)
    value.agreement.setChecked(True)
    value.send()
    sending = api.calls[-1]
    if failure == "official_rejection":
        api.resolve(sending, {"stage": "error", "msg": "官方拒绝本次短信登录"})
    elif failure == "invalid_ttl":
        api.resolve(sending, {"stage": "code_sent", "key": "opaque-key", "expires_in": 0})
    elif failure == "network":
        api.reject(sending)
    else:
        sending["done"]()
    api.resolve(sending, {"stage": "code_sent", "key": "late-key", "expires_in": 300})
    value.send()
    value.code.setText("123456")
    value.confirm()
    assert len(api.calls) == 1 and value._terminal and not value._closed
    assert errors == [value.message.text()] and SECRET not in errors[0]


@pytest.mark.parametrize("code,enabled", [("", False), ("123", False), ("1234", True),
                                            ("01234", True), ("001234", True), ("123a56", False)])
def test_telecom_accepts_four_to_six_digit_codes(code, enabled, telecom_dialog):
    value, api = telecom_code_sent(telecom_dialog)
    assert value.code.maxLength() == 6
    value.code.setText(code)
    assert value.confirm_button.isEnabled() is enabled
    value.confirm()
    assert len(api.calls) == (2 if enabled else 1)
    if enabled:
        assert api.calls[-1]["body"] == {"platform": "telecom", "key": "opaque-key", "code": code}


def test_telecom_only_closes_after_saved_state_readback_and_never_reconfirms(telecom_dialog):
    value, api = telecom_dialog
    saved = []
    value.saved.connect(saved.append)
    telecom_confirmed(telecom_dialog)
    state = api.calls[-1]
    assert state["method"] == "GET" and state["path"] == "/welfare/api/state"
    assert state["params"] == {"platform": "telecom"}
    assert value._checking_save and not value._closed and saved == []
    assert not value.confirm_button.isEnabled() and not value.send_button.isEnabled()
    assert value.code.text() == ""
    value.confirm()
    value.send()
    value._tick()
    assert len(api.calls) == 3
    api.resolve(state, {"platform": "telecom", "config": {"has_sessions": True}})
    api.resolve(state, {"platform": "telecom", "config": {"has_sessions": True}})
    assert saved == ["电信活动账号已保存"]
    assert value._closed and value.key == "" and not value._checking_save
    assert len(api.calls) == 3


@pytest.mark.parametrize("saved_flag", [None, False, "true", 1])
def test_telecom_requires_explicit_saved_confirmation_before_readback(saved_flag, telecom_dialog):
    value, api = telecom_code_sent(telecom_dialog)
    saved, errors = [], []
    value.saved.connect(saved.append)
    value.not_saved.connect(errors.append)
    value.code.setText("123456")
    value.confirm()
    api.resolve(api.calls[-1], {"stage": "success", "session_saved": saved_flag})
    assert saved == [] and len(errors) == 1
    assert value._terminal and not value._closed and not value._checking_save
    assert len(api.calls) == 2 and not any(call.get("method") == "GET" for call in api.calls)


@pytest.mark.parametrize("data", [None, {}, {"platform": "telecom", "config": []},
    {"platform": "kuaishou", "config": {"has_sessions": True}},
    {"platform": "telecom", "config": {"has_sessions": False}},
    {"platform": "telecom", "config": {"has_sessions": "true"}}])
def test_telecom_missing_saved_session_stays_open_and_reports_reason(data, telecom_dialog):
    value, api = telecom_dialog
    saved, errors = [], []
    value.saved.connect(saved.append)
    value.not_saved.connect(errors.append)
    telecom_confirmed(telecom_dialog)
    api.resolve(api.calls[-1], data)
    assert not value._closed and value._terminal and not value._checking_save
    assert saved == [] and len(errors) == 1 and errors[0] == value.message.text()
    assert "保存结果未确认" in errors[0]
    value.confirm()
    value.send()
    assert len(api.calls) == 3


@pytest.mark.parametrize("failure", ["network", "done_only", "synchronous"])
def test_telecom_saved_state_failure_is_terminal_and_does_not_expose_exception(failure, telecom_dialog, monkeypatch):
    value, api = telecom_dialog
    errors, saved = [], []
    value.not_saved.connect(errors.append)
    value.saved.connect(saved.append)
    if failure == "synchronous":
        monkeypatch.setattr(api, "get", Mock(side_effect=RuntimeError(SECRET)))
    telecom_confirmed(telecom_dialog)
    if failure == "network":
        api.reject(api.calls[-1])
    elif failure == "done_only":
        api.calls[-1]["done"]()
    if failure != "synchronous":
        api.resolve(api.calls[-1], {"platform": "telecom", "config": {"has_sessions": True}})
    assert value._terminal and not value._checking_save and not value._closed
    assert len(errors) == 1 and saved == []
    assert SECRET not in value.message.text()


@pytest.mark.parametrize("change", ["close", "generation", "key"])
def test_telecom_late_readback_cannot_close_or_emit_saved(change, telecom_dialog):
    value, api = telecom_confirmed(telecom_dialog)
    state = api.calls[-1]
    saved, errors = [], []
    value.saved.connect(saved.append)
    value.not_saved.connect(errors.append)
    if change == "close":
        value.reject()
    elif change == "generation":
        value._generation += 1
    else:
        value.key = "another-session"
    api.resolve(state, {"platform": "telecom", "config": {"has_sessions": True}})
    assert saved == [] and errors == []
    assert value._closed is (change == "close")
