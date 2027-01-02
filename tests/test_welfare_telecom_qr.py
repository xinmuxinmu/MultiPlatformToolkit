"""电信官方二维码状态与活动授权边界；全部离线且使用临时配置。"""
import base64
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import core, telecom, telecom_qr as qr

PHONE = "13800138000"
OTHER = "13900139000"
SECRET = "private-upstream-secret"


class Reply:
    def __init__(self, data=None, status=200, text="", headers=None):
        self.data, self.status_code, self.text = data, status, text
        self.headers = headers or {}

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class FakeHTTP:
    def __init__(self, gets=None, posts=None):
        self.headers, self.cookies = {}, requests.cookies.RequestsCookieJar()
        self.get = Mock(side_effect=gets or [Reply()])
        self.post = Mock(side_effect=posts or [])
        self.close = Mock()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(requests.Session, "get", Mock(side_effect=AssertionError("network forbidden")))
    monkeypatch.setattr(requests.Session, "post", Mock(side_effect=AssertionError("network forbidden")))
    monkeypatch.setattr(core, "HOME", tmp_path)
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(telecom, "_save_store", Mock(side_effect=AssertionError("unverified cache save")))
    qr._sessions.clear()
    yield
    for state in qr._sessions.values():
        qr._close(state.http)
    qr._sessions.clear()


def state_for(http, phase="01", baseline=""):
    state = qr._State(http, SECRET, baseline, phase=phase)
    qr._sessions["local-key"] = state
    return state


def test_create_real_returned_qr_with_opaque_local_key(monkeypatch):
    http = FakeHTTP(posts=[Reply({"result": 0, "uuid": SECRET, "text": "http://a.189.cn/xiazai?ctqrcode=official"})])
    monkeypatch.setattr(qr.requests, "Session", lambda: http)
    result = qr.create()
    assert set(result) == {"key", "img", "expires_in", "msg"}
    assert result["key"] != SECRET
    assert base64.b64decode(result["img"]).startswith(b"\x89PNG")
    assert result["expires_in"] == 120
    assert SECRET not in json.dumps(result)
    assert http.post.call_args.kwargs["data"] == {"m": "create"}
    assert http.cookies.get("qrLoginSerial") == SECRET
    assert not core.CONFIG_PATH.exists()


@pytest.mark.parametrize("data", [None, [], {"result": "0", "uuid": SECRET},
    {"result": "0", "uuid": SECRET, "text": "https://evil.example/?" + SECRET},
    {"result": "0", "uuid": SECRET, "text": "https://a.189.cn@evil.example/"},
    {"result": "0", "uuid": SECRET, "text": "https://a.189.cn/\n"},
    {"result": "0", "uuid": SECRET, "text": "https://a.189.cn:wrong/"}])
def test_malformed_create_is_closed_and_never_leaks(data, monkeypatch):
    http = FakeHTTP(posts=[Reply(data)])
    monkeypatch.setattr(qr.requests, "Session", lambda: http)
    with pytest.raises(qr.QRError) as exc:
        qr.create()
    assert SECRET not in str(exc.value)
    assert not qr._sessions
    assert qr._creating == 0
    http.close.assert_called_once()


def test_wait_then_confirm_uses_official_two_phases():
    http = FakeHTTP(posts=[Reply({"result": "100"}), Reply({"result": "0"}), Reply({"result": "101"})])
    state = state_for(http)
    assert qr.poll("local-key")["stage"] == "waiting"
    assert qr.poll("local-key")["stage"] == "confirm"
    assert qr.poll("local-key")["stage"] == "confirm"
    assert [call.kwargs["data"]["status"] for call in http.post.call_args_list] == ["01", "01", "02"]
    assert state.result is None


@pytest.mark.parametrize("phase,code,stage", [("01", "102", "expired"), ("02", "102", "cancelled"),
    ("01", "0000", "error"), ("02", "arbitrary" + SECRET, "error"), ("01", None, "error")])
def test_terminal_states_clear_secrets_and_are_idempotent(phase, code, stage):
    http = FakeHTTP(posts=[Reply({"result": code})])
    http.cookies.set("secret", SECRET, domain="login.189.cn")
    state = state_for(http, phase)
    result = qr.poll("local-key")
    assert result["stage"] == stage
    assert SECRET not in json.dumps(result)
    assert state.http is None and not state.uuid and not state.baseline
    assert not list(http.cookies)
    assert qr.poll("local-key") == result
    assert http.post.call_count == 1


def test_local_expiry_and_cancel_do_not_make_http_requests():
    http = FakeHTTP()
    state = state_for(http)
    state.born -= 121
    assert qr.poll("local-key")["stage"] == "expired"
    http.post.assert_not_called()
    http = FakeHTTP()
    state = state_for(http)
    assert qr.cancel("local-key")["stage"] == "cancelled"
    assert qr.poll("local-key")["stage"] == "cancelled"
    http.post.assert_not_called()
    assert qr.poll("missing")["stage"] == "expired"


def test_website_confirmation_without_bridge_is_never_success():
    http = FakeHTTP(gets=[Reply(text="official website landing")],
                    posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")
    result = qr.poll("local-key")
    assert result["stage"] == "bridge_missing"
    assert "已确认中国电信官网，AI奇遇授权尚未完成" in result["msg"]
    assert state.http is None and not state.uuid
    assert not core.CONFIG_PATH.exists()


@pytest.mark.parametrize("url", ["http://www.189.cn:8080/", "https://www.189.cn.evil.example/",
    "https://evil.example/", "https://user@www.189.cn/", "https://www.189.cn:444/",
    "https://www.189.cn/\n", "https://www.189.cn\\@evil.example/"])
def test_untrusted_callback_never_requested(url):
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": url})])
    state_for(http, "02")
    assert qr.poll("local-key")["stage"] == "error"
    http.get.assert_not_called()
    assert not core.CONFIG_PATH.exists()


@pytest.mark.parametrize("source,target", [
    ("http://www.189.cn/dqmh/sso?ticket=private#token", "https://www.189.cn/dqmh/sso?ticket=private#token"),
    ("http://www.189.cn:80/sso", "https://www.189.cn/sso"),
    ("http://login.189.cn/web/sso", "https://login.189.cn/web/sso"),
    ("https://e.189.cn:443/sso", "https://e.189.cn/sso"),
    ("http://m.imusic.cn/sso", "https://m.imusic.cn/sso"),
])
def test_official_http_is_upgraded_locally_and_legitimate_subdomains_work(source, target):
    http = FakeHTTP(gets=[Reply(text="official landing")], posts=[Reply({"result": "0000", "resUrl": source})])
    state_for(http, "02")
    result = qr.poll("local-key")
    assert result["stage"] == "bridge_missing"
    assert http.get.call_args.args[0] == target
    assert all(call.args[0].startswith("https://") for call in http.get.call_args_list)
    assert result["callback"]["scheme"] == "https"
    assert result["callback"]["port"] == 443
    assert not ({"query", "fragment", "path", "url"} & set(result["callback"]))
    assert "ticket=private" not in json.dumps(result)


def test_safe_callback_diagnostics_omit_credential_in_path_query_fragment():
    url = "https://www.189.cn:444/" + SECRET + "?ticket=" + SECRET + "#" + SECRET
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": url})])
    state_for(http, "02")
    result = qr.poll("local-key")
    assert result["stage"] == "error"
    assert result["callback"] == {"scheme": "https", "hostname": "www.189.cn", "port": 444}
    assert "https://www.189.cn:444" in result["msg"]
    assert SECRET not in json.dumps(result)
    http.get.assert_not_called()


def test_official_https_failure_never_downgrades():
    http = FakeHTTP(gets=[requests.exceptions.SSLError(SECRET)],
                    posts=[Reply({"result": "0000", "resUrl": "http://www.189.cn/sso?ticket=" + SECRET})])
    state_for(http, "02")
    result = qr.poll("local-key")
    assert result["stage"] == "error"
    assert http.get.call_count == 1 and http.get.call_args.args[0].startswith("https://")
    assert result["callback"]["https_upgraded"] is True
    assert SECRET not in json.dumps(result)
    assert result["callback"]["error_type"] == "tls"
    assert "TLS" in result["msg"]
    assert http.get.call_args.kwargs.get("verify", True) is True


@pytest.mark.parametrize("status", [204, 302, 403, 412, 429, 500])
def test_callback_http_failure_reports_only_safe_status_and_is_not_replayed(status, monkeypatch):
    url = "https://www.189.cn/" + SECRET + "?ticket=" + SECRET + "#" + SECRET
    http = FakeHTTP(gets=[Reply(status=status, text=SECRET)],
                    posts=[Reply({"result": "0000", "resUrl": url})])
    state = state_for(http, "02")
    verify = Mock()
    monkeypatch.setattr(qr, "_verify_activity", verify)
    result = qr.poll("local-key")
    assert result["stage"] == "error"
    assert "HTTP " + str(status) in result["msg"]
    assert result["callback"] == {"scheme": "https", "hostname": "www.189.cn", "port": 443,
        "http_status": status, "error_type": "redirect_missing_location" if status == 302 else "http_status"}
    assert SECRET not in json.dumps(result)
    assert qr.poll("local-key") == result
    assert http.get.call_count == http.post.call_count == 1
    verify.assert_not_called()
    assert state.http is None and not state.uuid
    assert not core.CONFIG_PATH.exists()


@pytest.mark.parametrize("exception,kind", [(requests.exceptions.ConnectTimeout, "connect_timeout"),
    (requests.exceptions.ReadTimeout, "read_timeout"), (requests.Timeout, "timeout"),
    (requests.exceptions.ProxyError, "proxy"), (requests.ConnectionError, "connection"),
    (requests.RequestException, "request")])
def test_callback_request_exception_uses_fixed_category_without_exception_url(exception, kind):
    http = FakeHTTP(gets=[exception("https://www.189.cn/" + SECRET + "?ticket=" + SECRET)],
                    posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/sso"})])
    state_for(http, "02")
    result = qr.poll("local-key")
    assert result["stage"] == "error"
    assert result["callback"]["error_type"] == kind
    assert "http_status" not in result["callback"]
    assert SECRET not in json.dumps(result)
    assert qr.poll("local-key") == result
    assert http.get.call_count == http.post.call_count == 1
    assert http.get.call_args.kwargs.get("verify", True) is True


def test_callback_clears_sensitive_headers_and_keeps_domain_scoped_cookie_jar(monkeypatch):
    http = FakeHTTP(gets=[Reply(status=302, headers={"Location": "https://ai.imusic.cn/landing"}), Reply()],
                    posts=[Reply({"result": "0000", "resUrl": "http://www.189.cn/sso"})])
    http.headers.update({"User-Agent": "test", "Accept": "text/html", "Authorization": SECRET,
                         "cookie": SECRET, "Referer": "https://login.189.cn/?ticket=" + SECRET,
                         "Origin": "https://login.189.cn", "X-Requested-With": SECRET, "Host": "login.189.cn"})
    http.auth = ("private", SECRET)
    http.cookies.set("website", SECRET, domain=".189.cn", path="/")
    http.cookies.set("music", "music-value", domain="ai.imusic.cn", path="/")
    observed = []

    def get(url, **kwargs):
        request = requests.Request("GET", url, headers=dict(http.headers)).prepare()
        cookie = requests.cookies.get_cookie_header(http.cookies, request) or ""
        observed.append((url, dict(http.headers), http.auth, cookie))
        return Reply(status=302, headers={"Location": "https://ai.imusic.cn/landing"}) if len(observed) == 1 else Reply()

    http.get.side_effect = get
    monkeypatch.setattr(qr, "_verify_activity", lambda *_: None)
    state_for(http, "02")
    assert qr.poll("local-key")["stage"] == "bridge_missing"
    assert len(observed) == 2
    assert observed[0][1] == observed[1][1] == {"User-Agent": "test", "Accept": "text/html"}
    assert observed[0][2] is observed[1][2] is None
    assert "website=" + SECRET in observed[0][3]
    assert "website" not in observed[1][3] and SECRET not in observed[1][3]
    assert observed[1][3] == "music=music-value"


def test_redirect_destination_is_rechecked_and_no_cookie_forwarded():
    http = FakeHTTP(gets=[Reply(status=302, headers={"Location": "https://evil.example/?token=" + SECRET})],
                    posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state_for(http, "02")
    result = qr.poll("local-key")
    assert result["stage"] == "error" and SECRET not in json.dumps(result)
    assert http.get.call_count == 1
    assert http.get.call_args.kwargs["allow_redirects"] is False


def test_callback_timeout_is_terminal_and_not_replayed():
    http = FakeHTTP(gets=[requests.Timeout(SECRET)], posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state_for(http, "02")
    result = qr.poll("local-key")
    assert result["stage"] == "error"
    assert SECRET not in json.dumps(result)
    assert qr.poll("local-key") == result
    assert http.get.call_count == 1 and http.post.call_count == 1


def test_late_callback_after_expiry_cannot_save(monkeypatch):
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")

    def bridge(*_):
        state.born -= 121
        return {"phone": PHONE, "token": SECRET}

    monkeypatch.setattr(qr, "_follow_callback", bridge)
    assert qr.poll("local-key")["stage"] == "expired"
    assert not core.CONFIG_PATH.exists()


def test_poll_network_failure_can_retry_before_confirmation():
    http = FakeHTTP(posts=[requests.Timeout(SECRET), Reply({"result": "100"})])
    state_for(http)
    assert qr.poll("local-key")["stage"] == "waiting"
    assert qr.poll("local-key")["stage"] == "waiting"
    assert http.post.call_count == 2


def test_activity_exchange_requires_independent_identity_and_score(monkeypatch):
    website = FakeHTTP()
    website.cookies.set("website", SECRET, domain="login.189.cn")
    exchange = FakeHTTP(posts=[Reply({"returnCode": "0000", "mobile": PHONE, "token": "activity-token"})])
    exchange.cookies.set("music", "music-cookie", domain="ai.imusic.cn")
    independent = FakeHTTP()
    sessions = iter([exchange, independent])
    monkeypatch.setattr(qr.requests, "Session", lambda: next(sessions))
    order = []

    def login(client):
        order.append("identity")
        assert client.phone == PHONE
        assert client.config["session_renew_enable"] is False
        assert client.session.cookies.get("website") is None
        client.token, client.ticket = "rotated-token", "ticket"
        client._save_session()  # Volatile override cannot persist before verify.

    def score(client):
        order.append("score")
        return {"total": 1, "remaining": 1}

    monkeypatch.setattr(telecom.Client, "login", login)
    monkeypatch.setattr(telecom.Client, "score", score)
    account = qr._verify_activity(qr._State(website, SECRET, ""), {"ticket": "real-ticket", "unknown": SECRET})
    assert order == ["identity", "score"]
    assert account["phone"] == PHONE and account["token"] == "rotated-token"
    assert "unknown" not in exchange.post.call_args.kwargs["json"]
    assert exchange.cookies.get("website") is None
    telecom._save_store.assert_not_called()


@pytest.mark.parametrize("data", [{"returnCode": "0001", "token": SECRET},
    {"returnCode": "0000", "token": SECRET, "mobile": "masked"}])
def test_invalid_activity_exchange_never_validates_or_saves(data, monkeypatch):
    exchange = FakeHTTP(posts=[Reply(data)])
    monkeypatch.setattr(qr.requests, "Session", lambda: exchange)
    login = Mock()
    monkeypatch.setattr(telecom.Client, "login", login)
    with pytest.raises(qr.QRError) as exc:
        qr._verify_activity(qr._State(FakeHTTP(), SECRET, ""), {"ticket": "ticket"})
    assert SECRET not in str(exc.value)
    login.assert_not_called()
    assert not core.CONFIG_PATH.exists()


def test_independent_identity_failure_does_not_save(monkeypatch):
    exchange = FakeHTTP(posts=[Reply({"returnCode": "0000", "token": SECRET, "mobile": PHONE})])
    sessions = iter([exchange, FakeHTTP()])
    monkeypatch.setattr(qr.requests, "Session", lambda: next(sessions))
    monkeypatch.setattr(telecom.Client, "login", Mock(side_effect=telecom.TelecomError("mismatch")))
    score = Mock()
    monkeypatch.setattr(telecom.Client, "score", score)
    with pytest.raises(qr.QRError, match="独立身份"):
        qr._verify_activity(qr._State(FakeHTTP(), SECRET, ""), {"ticket": "ticket"})
    score.assert_not_called()
    telecom._save_store.assert_not_called()
    assert not core.CONFIG_PATH.exists()


def test_readonly_score_failure_cannot_save(monkeypatch):
    exchange = FakeHTTP(posts=[Reply({"returnCode": "0000", "token": SECRET, "mobile": PHONE})])
    sessions = iter([exchange, FakeHTTP()])
    monkeypatch.setattr(qr.requests, "Session", lambda: next(sessions))
    monkeypatch.setattr(telecom.Client, "login", Mock())
    monkeypatch.setattr(telecom.Client, "score", Mock(side_effect=telecom.TelecomError("score unavailable")))
    with pytest.raises(qr.QRError, match="积分只读"):
        qr._verify_activity(qr._State(FakeHTTP(), SECRET, ""), {"ticket": "ticket"})
    telecom._save_store.assert_not_called()
    assert not core.CONFIG_PATH.exists()


def test_success_merges_latest_other_accounts_and_deduplicates(monkeypatch):
    old = [{"phone": PHONE, "token": "old", "remark": "keep"}, {"phone": PHONE, "token": "duplicate"}]
    state = state_for(FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})]),
                      "02", json.dumps(old))
    current = old + [{"phone": OTHER, "token": "other"}]
    core.save_config("telecom", {"sessions": json.dumps(current), "claim_enable": False})
    monkeypatch.setattr(qr, "_follow_callback", lambda *_: {"phone": PHONE, "token": SECRET, "ticket": "", "cookie": {}})
    result = qr.poll("local-key")
    assert result["stage"] == "success" and result["who"] == "138****8000"
    assert PHONE not in json.dumps(result) and SECRET not in json.dumps(result)
    config = core.load_config("telecom")
    saved = json.loads(config["sessions"])
    assert saved == [{"phone": PHONE, "token": SECRET, "remark": "keep", "ticket": "", "cookie": {}},
                     {"phone": OTHER, "token": "other"}]
    assert config["claim_enable"] is False
    assert state.http is None and not state.baseline


def test_success_is_readable_by_task_account_parser(monkeypatch):
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")
    account = {"phone": PHONE, "token": SECRET, "ticket": "verified-ticket",
               "cookie": {"activity-session": "verified-cookie"}}
    bridge = Mock(return_value=account)
    monkeypatch.setattr(qr, "_follow_callback", bridge)

    result = qr.poll("local-key")

    assert result["stage"] == "success"
    assert state.committed
    assert telecom.parse_accounts(core.load_config("telecom")) == [account]
    assert core.public_config("telecom")["has_sessions"] is True
    assert qr.poll("local-key") == result
    assert http.post.call_count == bridge.call_count == 1


@pytest.mark.parametrize("lost", ["write", "token", "ticket", "cookie"])
def test_save_without_complete_task_readback_cannot_report_success(lost, monkeypatch):
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")
    account = {"phone": PHONE, "token": SECRET, "ticket": "verified-ticket",
               "cookie": {"activity-session": "verified-cookie"}}
    bridge = Mock(return_value=account)
    monkeypatch.setattr(qr, "_follow_callback", bridge)
    original_save = core.save_config

    def incomplete_save(platform, values):
        if lost == "write":
            return {"has_sessions": True}
        rows = json.loads(values["sessions"])
        rows[0].pop(lost)
        return original_save(platform, {"sessions": json.dumps(rows)})

    save = Mock(side_effect=incomplete_save)
    monkeypatch.setattr(core, "save_config", save)

    result = qr.poll("local-key")

    assert result["stage"] == "error"
    assert "写入结果未确认" in result["msg"]
    assert not state.committed
    assert PHONE not in json.dumps(result) and SECRET not in json.dumps(result)
    assert qr.poll("local-key") == result
    assert http.post.call_count == bridge.call_count == save.call_count == 1


@pytest.mark.parametrize("failure", ["save", "readback"])
def test_save_or_task_readback_exception_is_redacted_and_not_replayed(failure, monkeypatch):
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")
    bridge = Mock(return_value={"phone": PHONE, "token": SECRET})
    monkeypatch.setattr(qr, "_follow_callback", bridge)
    target = core if failure == "save" else telecom
    method = "save_config" if failure == "save" else "parse_accounts"
    failed = Mock(side_effect=RuntimeError(SECRET))
    monkeypatch.setattr(target, method, failed)

    result = qr.poll("local-key")

    assert result["stage"] == "error"
    assert "保存或回读失败" in result["msg"]
    assert not state.committed
    assert PHONE not in json.dumps(result) and SECRET not in json.dumps(result)
    assert qr.poll("local-key") == result
    assert http.post.call_count == bridge.call_count == failed.call_count == 1


def test_old_session_cannot_overwrite_manually_updated_identity(monkeypatch):
    state_for(FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})]), "02")
    core.save_config("telecom", {"sessions": json.dumps([{"phone": PHONE, "token": "new-manual"}])})
    monkeypatch.setattr(qr, "_follow_callback", lambda *_: {"phone": PHONE, "token": SECRET})
    assert qr.poll("local-key")["stage"] == "error"
    assert json.loads(core.load_config("telecom")["sessions"])[0]["token"] == "new-manual"


def test_concurrent_poll_validates_and_saves_once(monkeypatch):
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state_for(http, "02")
    bridge = Mock(return_value={"phone": PHONE, "token": SECRET})
    monkeypatch.setattr(qr, "_follow_callback", bridge)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(qr.poll, ["local-key", "local-key"]))
    assert results[0] == results[1] and results[0]["stage"] == "success"
    assert http.post.call_count == bridge.call_count == 1


def test_cancel_during_callback_prevents_save(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")

    def bridge(*_):
        entered.set()
        assert release.wait(2)
        return {"phone": PHONE, "token": SECRET}

    monkeypatch.setattr(qr, "_follow_callback", bridge)
    with ThreadPoolExecutor(max_workers=2) as pool:
        polling = pool.submit(qr.poll, "local-key")
        assert entered.wait(2)
        cancelling = pool.submit(qr.cancel, "local-key")
        assert state.cancelled.wait(2)
        release.set()
        assert polling.result(timeout=2)["stage"] == "cancelled"
        assert cancelling.result(timeout=2)["stage"] == "cancelled"
    assert not core.CONFIG_PATH.exists()
    assert state.http is None and not state.uuid


def test_cancel_before_commit_gate_prevents_config_write(monkeypatch):
    about_to_save = threading.Event()
    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")
    monkeypatch.setattr(qr, "_follow_callback", lambda *_: {"phone": PHONE, "token": SECRET})
    original_save_account = qr._save_account

    def save_account(*args):
        about_to_save.set()
        return original_save_account(*args)

    monkeypatch.setattr(qr, "_save_account", save_account)
    with ThreadPoolExecutor(max_workers=2) as pool:
        # The worker can reach save but cannot acquire the config lock yet.
        # Cancellation obtains its gate first and must prevent any write.
        with core._lock:
            polling = pool.submit(qr.poll, "local-key")
            assert about_to_save.wait(2)
            cancelling = pool.submit(qr.cancel, "local-key")
            assert state.cancelled.wait(2)
        assert polling.result(timeout=2)["stage"] == "cancelled"
        assert cancelling.result(timeout=2)["stage"] == "cancelled"
    assert not state.committed
    assert not core.CONFIG_PATH.exists()


def test_cancel_after_commit_started_waits_and_returns_confirmed_success(monkeypatch):
    entered_save, release_save = threading.Event(), threading.Event()

    class ObservedGate:
        def __init__(self):
            self.lock, self.count_lock = threading.RLock(), threading.Lock()
            self.attempts = 0
            self.second_attempt = threading.Event()

        def __enter__(self):
            with self.count_lock:
                self.attempts += 1
                if self.attempts == 2:
                    self.second_attempt.set()
            self.lock.acquire()
            return self

        def __exit__(self, *_):
            self.lock.release()

    http = FakeHTTP(posts=[Reply({"result": "0000", "resUrl": "https://www.189.cn/"})])
    state = state_for(http, "02")
    state.commit_gate = ObservedGate()
    monkeypatch.setattr(qr, "_follow_callback", lambda *_: {"phone": PHONE, "token": SECRET})
    original_save = core.save_config

    def paused_save(platform, values):
        entered_save.set()
        assert release_save.wait(2)
        return original_save(platform, values)

    monkeypatch.setattr(core, "save_config", paused_save)
    with ThreadPoolExecutor(max_workers=2) as pool:
        polling = pool.submit(qr.poll, "local-key")
        assert entered_save.wait(2)
        cancelling = pool.submit(qr.cancel, "local-key")
        assert state.commit_gate.second_attempt.wait(2)
        # cancel() has reached the gate while the successful commit owns it;
        # it cannot claim cancellation before the durable write completes.
        assert not state.cancelled.is_set()
        assert not cancelling.done()
        release_save.set()
        result = polling.result(timeout=2)
        assert result["stage"] == "success"
        assert cancelling.result(timeout=2) == result
    assert state.committed and not state.cancelled.is_set()
    assert json.loads(core.load_config("telecom")["sessions"])[0]["token"] == SECRET
