import copy
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from app import quick_login
from modules.account_center import cookies as cookie_accounts
from modules.signin import core, routes


@pytest.fixture
def account_paths(tmp_path, monkeypatch):
    config_path = tmp_path / "signin.json"
    store_path = tmp_path / "accounts.json"
    monkeypatch.setattr(core, "CONFIG_PATH", config_path)
    monkeypatch.setattr(cookie_accounts, "STORE_PATH", store_path)
    return config_path, store_path


def test_tieba_platform_reuses_generic_browser_login():
    core._bind_tieba_login()
    spec = quick_login.PLATFORMS["tieba"]
    assert spec["name"] == "百度贴吧"
    assert spec["login_url"].startswith("https://tieba.baidu.com")
    assert "BDUSS" in spec["need"]
    assert "baidu.com" in spec["cookie_domains"]
    assert ".baidu.com" in spec["cookie_domains"]
    assert "tieba.baidu.com" in spec["cookie_domains"]
    # passport.baidu.com 的 Cookie 浏览器不会发给贴吧，不能混进来
    assert "passport.baidu.com" not in spec["cookie_domains"]
    assert spec["port"] == 9355
    assert spec["action_label"] == "浏览器登录"
    assert spec["verify"] is core._verify_tieba_login
    assert spec["save"] is core._save_tieba_login


def test_verify_tieba_login_requires_is_login_and_reads_nickname(monkeypatch):
    calls = []

    def fake_request(url, **kwargs):
        calls.append(url)
        if url.endswith("/dc/common/tbs"):
            return 200, {}, json.dumps({"tbs": "abc", "is_login": 1})
        return 200, {}, json.dumps({"no": 0, "data": {"name_show": "贴吧昵称"}})

    monkeypatch.setattr(core, "request", fake_request)
    assert core._verify_tieba_login("BDUSS=ok") == (True, "贴吧昵称")
    assert any(url.endswith("/f/user/json_userinfo") for url in calls)


def test_verify_tieba_login_rejects_guest_and_non_json(monkeypatch):
    monkeypatch.setattr(core, "request", lambda *a, **k: (
        200, {}, json.dumps({"tbs": "", "is_login": 0})))
    assert core._verify_tieba_login("BAIDUID=guest") == (False, "")

    monkeypatch.setattr(core, "request", lambda *a, **k: (200, {}, "<html>oops</html>"))
    assert core._verify_tieba_login("BAIDUID=guest") == (False, "")

    monkeypatch.setattr(core, "request", lambda *a, **k: (403, {}, "{}"))
    with pytest.raises(RuntimeError):
        core._verify_tieba_login("BDUSS=blocked")


def test_save_tieba_login_upserts_account_and_feeds_config(account_paths):
    assert core._save_tieba_login("BDUSS=first;  STOKEN=s1", "囧菌") is None
    accounts = cookie_accounts.list_accounts("signin_tieba")["accounts"]
    assert len(accounts) == 1
    assert accounts[0]["active"] is True
    assert accounts[0]["source"] == "login"
    assert "囧菌" in accounts[0]["name"]
    assert cookie_accounts.get_credentials("signin_tieba") == {
        "cookie": "BDUSS=first; STOKEN=s1"}
    assert core.load_config()["tieba"]["cookie"] == "BDUSS=first; STOKEN=s1"

    # 同一昵称再次登录：原地更新，不新增账号
    core._save_tieba_login("BDUSS=second; STOKEN=s2", "囧菌")
    accounts = cookie_accounts.list_accounts("signin_tieba")["accounts"]
    assert len(accounts) == 1
    assert cookie_accounts.get_credentials("signin_tieba") == {
        "cookie": "BDUSS=second; STOKEN=s2"}
    assert core.load_config()["tieba"]["cookie"] == "BDUSS=second; STOKEN=s2"

    # 换一个账号：新增并切换为当前账号
    core._save_tieba_login("BDUSS=other", "小号")
    accounts = cookie_accounts.list_accounts("signin_tieba")["accounts"]
    assert len(accounts) == 2
    active = next(row for row in accounts if row["active"])
    assert "小号" in active["name"]
    assert core.load_config()["tieba"]["cookie"] == "BDUSS=other"


def test_tieba_browser_login_routes():
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    try:
        monkeypatch_values = {"stage": "waiting", "msg": "在弹出的窗口里登录百度贴吧，登完回到这里点一下按钮",
                              "cookie": "", "qr": "", "who": ""}
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(core, "tieba_login_start", lambda: True)
            mp.setattr(core, "tieba_login_grab", lambda: monkeypatch_values)
            mp.setattr(core, "tieba_login_snapshot", lambda: monkeypatch_values)
            started = client.post("/signin/api/tieba-login")
            assert started.status_code == 200
            assert started.json() == {"ok": True, "error": "", "note": ""}
            grabbed = client.post("/signin/api/tieba-login-grab")
            assert grabbed.json() == monkeypatch_values
            status = client.get("/signin/api/tieba-login-status")
            assert status.json() == monkeypatch_values
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(core, "tieba_login_start", lambda: False)
            again = client.post("/signin/api/tieba-login")
            assert again.json()["ok"] is True
            assert "已经开着" in again.json()["note"]
    finally:
        client.close()


def test_grab_filters_cookies_to_baidu_domains(monkeypatch):
    """quick_login 只收集浏览器会发给 tieba.baidu.com 的 Cookie，并校验后保存。"""
    spec = copy.deepcopy(quick_login.PLATFORMS["tieba"])
    saved = []

    def verify(cookie):
        return ("BDUSS=" in cookie and "STOKEN=" not in cookie, "囧菌")

    spec["verify"] = verify
    spec["save"] = lambda cookie, who: saved.append((cookie, who))
    monkeypatch.setitem(quick_login.PLATFORMS, "tieba", spec)
    session = quick_login.LoginSession("tieba")
    session.ws = object()  # 绕过真实 WebSocket，只测 Cookie 过滤与校验保存
    session._cookies = lambda: [
        {"name": "BDUSS", "value": "ok", "domain": ".baidu.com"},
        {"name": "BAIDUID", "value": "bid", "domain": "baidu.com"},
        {"name": "TIEBA_USERTYPE", "value": "t", "domain": "tieba.baidu.com"},
        {"name": "STOKEN", "value": "should-drop", "domain": "passport.baidu.com"},
        {"name": "OTHER", "value": "x", "domain": ".example.com"},
    ]

    result = session.grab()
    assert result["stage"] == "success"
    assert result["who"] == "囧菌"
    assert len(saved) == 1
    cookie, who = saved[0]
    assert "BDUSS=ok" in cookie
    assert "BAIDUID=bid" in cookie
    assert "TIEBA_USERTYPE=t" in cookie
    assert "STOKEN" not in cookie
    assert "OTHER" not in cookie
    assert who == "囧菌"


def test_grab_reports_not_logged_in_until_bduss_present(monkeypatch):
    spec = copy.deepcopy(quick_login.PLATFORMS["tieba"])
    spec["verify"] = lambda cookie: (True, "")
    spec["save"] = lambda cookie, who: None
    monkeypatch.setitem(quick_login.PLATFORMS, "tieba", spec)
    session = quick_login.LoginSession("tieba")
    session.ws = object()
    session._cookies = lambda: [
        {"name": "BAIDUID", "value": "guest", "domain": ".baidu.com"},
    ]
    result = session.grab()
    assert result["stage"] != "success"
    assert "BDUSS" in result["msg"]