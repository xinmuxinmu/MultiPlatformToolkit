"""电信短信分发与协议同意标记回归；不发送真实短信。"""
import socket
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

PHONE = "13800138000"


@pytest.fixture
def client(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from modules.welfare import core, routes
    for name, value in [("HOME", tmp_path), ("CONFIG_PATH", tmp_path / "config.json"),
                        ("STATE_PATH", tmp_path / "state.json")]:
        monkeypatch.setattr(core, name, value)
    monkeypatch.setattr("requests.sessions.Session.request",
                        Mock(side_effect=AssertionError("offline test attempted HTTP")))
    monkeypatch.setattr("urllib.request.urlopen",
                        Mock(side_effect=AssertionError("offline test attempted HTTP")))
    monkeypatch.setattr("webbrowser.open",
                        Mock(side_effect=AssertionError("offline test attempted browser")))
    monkeypatch.setattr("subprocess.Popen",
                        Mock(side_effect=AssertionError("offline test attempted process")))
    original_connect = socket.socket.connect

    def local_only(sock, address):
        # Windows asyncio creates its socketpair over loopback.
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return original_connect(sock, address)
        raise AssertionError("offline test attempted external socket")

    monkeypatch.setattr(socket.socket, "connect", local_only)
    application = FastAPI()
    application.include_router(routes.router)
    with TestClient(application) as value:
        yield value


@pytest.mark.parametrize("agreed,expected", [(True, True), (False, False), (None, False),
                                              ("true", False), (1, False)])
def test_telecom_send_route_requires_explicit_boolean_consent(client, monkeypatch, agreed, expected):
    from modules.welfare import login
    delegate = Mock(return_value={"stage": "code_sent"})
    monkeypatch.setattr(login, "sms_send", delegate)
    body = {"platform": "telecom", "phone": PHONE}
    if agreed is not None:
        body["agreed"] = agreed
    response = client.post("/welfare/api/login/sms-send", json=body)
    assert response.status_code == 200
    delegate.assert_called_once_with("telecom", PHONE, agreed=expected)


@pytest.mark.parametrize("operation,body,args", [
    ("confirm", {"key": "opaque", "code": "123456"}, ("telecom", "opaque", "123456")),
    ("cancel", {"key": "opaque"}, ("telecom", "opaque")),
])
def test_telecom_confirmation_and_cancel_use_shared_routes(client, monkeypatch, operation, body, args):
    from modules.welfare import login
    delegate = Mock(return_value={"stage": "cancelled"})
    monkeypatch.setattr(login, "sms_" + operation, delegate)
    response = client.post("/welfare/api/login/sms-" + operation, json={"platform": "telecom", **body})
    assert response.status_code == 200
    delegate.assert_called_once_with(*args)


@pytest.mark.parametrize("operation,args,kwargs", [
    ("send", (PHONE,), {"agreed": True}),
    ("confirm", ("opaque", "123456"), {}),
    ("cancel", ("opaque",), {}),
])
def test_sms_dispatch_uses_telecom_backend_once(monkeypatch, operation, args, kwargs):
    from modules.welfare import login, telecom_sms
    result = {"stage": "cancelled"}
    delegate = Mock(return_value=result)
    monkeypatch.setattr(telecom_sms, operation, delegate)
    assert getattr(login, "sms_" + operation)("telecom", *args, **kwargs) == result
    delegate.assert_called_once_with(*args, **kwargs)
