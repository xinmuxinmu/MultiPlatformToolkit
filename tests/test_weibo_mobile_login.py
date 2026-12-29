"""Isolated tests: no live accounts, HTTP or device control."""
import base64
import copy
from email.message import Message
from http.cookiejar import Cookie
import io
import json
from pathlib import Path
import sys
import threading
import urllib.request
from urllib.response import addinfourl

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.signin import core, mobile_login as login
from modules.account_center import cookies as accounts

PNG = b"\x89PNG\r\n\x1a\n" + b"test-image"
REAL_OPENER_OPEN = urllib.request.OpenerDirector.open


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "signin.json")
    monkeypatch.setattr(accounts, "STORE_PATH", tmp_path / "accounts.json")
    def forbidden(*args, **kwargs):
        raise AssertionError("Real HTTP or browser must not run in these tests")
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", forbidden)
    monkeypatch.setattr(core, "find_browser", forbidden)
    monkeypatch.setattr(core, "launch_browser", forbidden)
    monkeypatch.setattr(core, "request", forbidden)


class FakeSession:
    def __init__(self, codes=(50114001, 50114002, 20000000)):
        self.codes = iter(codes)
        self.checked = []
        self.finished = False
        self.verified = False

    def request(self, url):
        assert url == login.LOGIN_PAGE

    def api(self, path, params, **kwargs):
        self.checked.append((path, params))
        if path.endswith("config"):
            return {"retcode": 20000000, "data": {"show_qr": 1}}
        if path.endswith("image"):
            return {"retcode": 20000000, "data": {"qrid": "private-qrid", "image": "private-image"}}
        code = next(self.codes)
        return {"retcode": code, "data": {"url": "https://passport.weibo.com/login?ticket=private-ticket"},
                "msg": "must not echo private-qrid or private-ticket"}

    def qr_image(self, image):
        return "data:image/png;base64," + base64.b64encode(PNG).decode()

    def finish(self, url, check):
        check()
        self.finished = True

    def verify(self):
        self.verified = True
        return "101", "SUB=private-mobile-cookie"


def run_login(session=None, saver=None, **kwargs):
    session = session or FakeSession()
    saved = []
    manager = login.MobileQrLogin(session_factory=lambda: session,
                                 context_factory=lambda: {}, identify=lambda c: c,
                                 saver=saver or (lambda *args: saved.append(args)), interval=0,
                                 **kwargs)
    manager._run(0, manager.cancel_event, {})
    return manager, saved, session


def test_success_requires_finish_and_independent_identity_readback():
    manager, saved, session = run_login()
    assert session.finished and session.verified
    assert saved == [("101", "SUB=private-mobile-cookie", {})]
    state = manager.snapshot()
    assert state["stage"] == "success" and state["qr"] == "" and state["uid"] == "101"
    assert "private-" not in json.dumps(state)
    assert session.checked[-1][1]["rid"] == "norid"


@pytest.mark.parametrize("code", [50114003, 50114004, 50114015, 999999])
def test_expiry_rejection_and_messages_do_not_save_or_expose_server_secrets(code):
    manager, saved, session = run_login(FakeSession((code,)))
    assert manager.snapshot()["stage"] == "error"
    assert saved == [] and not session.finished
    assert "private-" not in json.dumps(manager.snapshot())


def test_waiting_then_confirm_state_before_sso():
    stages = []
    manager = login.MobileQrLogin(context_factory=lambda: {}, identify=lambda c: c, interval=0)
    class Session(FakeSession):
        def api(self, path, params, **kwargs):
            if path.endswith("check"):
                stages.append(manager.snapshot()["stage"])
            return super().api(path, params, **kwargs)
    manager.session_factory = Session
    manager.saver = lambda *args: None
    manager._run(0, manager.cancel_event, {})
    assert stages == ["waiting", "waiting", "confirm"]


def test_guest_or_verification_failure_does_not_save():
    class Guest(FakeSession):
        def verify(self):
            raise login.MobileLoginError("手机版登录态未通过核验")
    manager, saved, _ = run_login(Guest((20000000,)))
    assert manager.snapshot()["stage"] == "error" and saved == []


def test_network_exception_does_not_echo_ticket():
    class Failed(FakeSession):
        def finish(self, *args):
            raise RuntimeError("https://passport.weibo.com/?ticket=private-ticket")
    manager, saved, _ = run_login(Failed((20000000,)))
    assert manager.snapshot()["stage"] == "error" and not saved
    assert "private-ticket" not in json.dumps(manager.snapshot())


def test_timeout_does_not_save():
    manager, saved, _ = run_login(timeout=0)
    assert "超时" in manager.snapshot()["msg"] and not saved


def test_cancel_during_inflight_poll_drops_old_success_and_allows_restart():
    entered, released, finished = threading.Event(), threading.Event(), threading.Event()
    saved = []
    class Blocked(FakeSession):
        def api(self, path, params, **kwargs):
            if path.endswith("check"):
                entered.set()
                assert released.wait(3)
            return super().api(path, params, **kwargs)
    session = Blocked((20000000,))
    manager = login.MobileQrLogin(session_factory=lambda: session, context_factory=lambda: {},
                                 identify=lambda c: c, saver=lambda *a: saved.append(a), interval=0)
    def work():
        try:
            manager._run(0, manager.cancel_event, {})
        finally:
            finished.set()
    thread = threading.Thread(target=work)
    thread.start()
    assert entered.wait(3)
    assert manager.cancel()
    released.set()
    assert finished.wait(3)
    thread.join()
    assert manager.snapshot()["stage"] == "cancelled" and not saved
    assert manager.snapshot()["qr"] == "" and not session.finished
    assert not manager.cancel()


def test_start_claims_busy_before_thread_runs(monkeypatch):
    launched = []
    class Thread:
        def __init__(self, **kwargs):
            launched.append(kwargs)
        def start(self):
            pass
    monkeypatch.setattr(login.threading, "Thread", Thread)
    manager = login.MobileQrLogin(context_factory=lambda: {})
    assert manager.start() and not manager.start()
    assert len(launched) == 1
    assert manager.cancel() and manager.start()
    manager._set(1, stage="success", qr="old-secret")
    assert manager.snapshot()["stage"] == "launching" and manager.snapshot()["qr"] == ""


@pytest.mark.parametrize("url", ["http://evil.test/", "https://m.weibo.cn.evil.test/",
                                  "https://evil.test/", "https://m.weibo.cn:444/",
                                  "https://user:pass@m.weibo.cn/", "file:///secret"])
def test_nonofficial_redirects_are_blocked(url):
    with pytest.raises(login.MobileLoginError):
        login.official_url(url)


@pytest.mark.parametrize("host", ["passport.sina.cn.evil.test", "evil-passport.sina.cn", "sina.cn"])
def test_sina_mobile_node_does_not_allow_lookalike_or_parent_hosts(host):
    with pytest.raises(login.MobileLoginError):
        login.official_url(f"https://{host}/sso/crossdomain?ticket=private")


def test_real_opener_complete_sina_mobile_sso_cookie_handoff_and_account_save(monkeypatch):
    """Exercise real urllib redirect/CookieJar handlers, with HTTPS transport replaced."""
    context = prepared_account()
    calls = []

    class Transport(urllib.request.BaseHandler):
        handler_order = 100

        def https_open(self, request):
            url = login.urlparse(request.full_url)
            calls.append((url.hostname, url.path, request.get_header("Cookie", "")))
            headers, status = Message(), 200
            body = b""
            if url.path == "/sso/signin":
                headers.add_header("Set-Cookie", "X-CSRF-TOKEN=csrf-private; Path=/; Secure")
                body = b"official login"
            elif url.path == "/sso/v2/web/config":
                assert request.get_header("X-csrf-token") == "csrf-private"
                assert request.get_method() == "POST"
                body = json.dumps({"retcode": 20000000, "data": {"show_qr": 1}}).encode()
            elif url.path == "/sso/v2/qrcode/image":
                body = json.dumps({"retcode": 20000000, "data": {
                    "qrid": "private-qrid", "image": "data:image/png;base64," + base64.b64encode(PNG).decode()}}).encode()
            elif url.path == "/sso/v2/qrcode/check":
                body = json.dumps({"retcode": 20000000, "data": {
                    "url": "https://login.sina.com.cn/sso/login.php?ticket=private-ticket"}}).encode()
            elif url.hostname == "login.sina.com.cn" and url.path == "/sso/login.php":
                assert not request.has_header("X-csrf-token")
                assert "csrf-private" not in request.get_header("Cookie", "")
                status = 302
                headers["Location"] = "https://passport.sina.cn/sso/crossdomain?ticket=private-ticket"
                headers.add_header("Set-Cookie", "SINA=private-sina; Domain=.sina.com.cn; Path=/; Secure")
            elif url.hostname == "passport.sina.cn" and url.path == "/sso/crossdomain":
                assert request.get_header("Cookie", "") == ""
                headers.add_header("Set-Cookie", "M_SINA=private-mobile-sina; Domain=.sina.cn; Path=/; Secure")
                body = (b'<script>location.href="https://passport.weibo.cn/sso/crossdomain?'
                        b'ticket=private-ticket&amp;url=https%3A%2F%2Fm.weibo.cn%2F";</script>')
            elif url.hostname == "passport.weibo.cn" and url.path == "/sso/crossdomain":
                assert request.get_header("Cookie", "") == ""
                assert "&amp;" not in request.full_url
                status = 302
                headers["Location"] = "https://m.weibo.cn/"
                headers.add_header("Set-Cookie", "SUB=verified-mobile; Domain=.weibo.cn; Path=/; Secure")
            elif url.hostname == "m.weibo.cn" and url.path == "/":
                assert "SUB=verified-mobile" in request.get_header("Cookie", "")
                assert "private-sina" not in request.get_header("Cookie", "")
                body = b'<script>location.href="sinaweibo://browser";</script>'
            elif url.hostname == "m.weibo.cn" and url.path == "/api/config":
                assert "SUB=verified-mobile" in request.get_header("Cookie", "")
                body = b'{"ok":1,"data":{"login":true,"uid":"101","st":"private-st"}}'
            else:
                raise AssertionError("Unexpected HTTPS request")
            response = addinfourl(io.BytesIO(body), headers, request.full_url, status)
            response.msg = "Found" if status == 302 else "OK"
            return response

        def http_open(self, request):
            raise AssertionError("Cleartext HTTP must never run")

    # Restore the normal orchestration only; the first HTTPS handler above
    # supplies every response and rejects unexpected destinations.
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", REAL_OPENER_OPEN)
    session = login.LoginSession()
    session.opener = urllib.request.build_opener(
        Transport(), login._Redirects(), urllib.request.HTTPCookieProcessor(session.jar))
    manager = login.MobileQrLogin(session_factory=lambda: session,
                                 context_factory=lambda: context, identify=lambda c: c, interval=0)
    manager._run(0, manager.cancel_event, context)
    assert manager.snapshot()["stage"] == "success", manager.snapshot()
    assert "private" not in json.dumps(manager.snapshot())
    assert accounts.active_account_id("signin_weibo") == context["account_id"]
    assert accounts.get_credentials("signin_weibo") == {
        "cookie": "SUB=desktop", "mtask_cookie": "SUB=verified-mobile"}
    assert [host for host, path, _ in calls if path in {"/sso/login.php", "/sso/crossdomain"}] == [
        "login.sina.com.cn", "passport.sina.cn", "passport.weibo.cn"]


def test_official_sina_success_page_without_mobile_auth_is_not_saved():
    session = login.LoginSession()
    def request(url, **kwargs):
        if url == login.MOBILE + "api/config":
            return url, "application/json", b'{"ok":1,"data":{"login":false,"st":"guest"}}'
        if url == login.MOBILE:
            return url, "text/html", b"guest page"
        return url, "text/html", b'<p>Login success</p><script>window.onload=function(){location.href="https://m.weibo.cn/";};</script>'
    session.request = request
    session.finish("https://passport.sina.cn/sso/crossdomain?entry=wapsso")
    with pytest.raises(login.MobileLoginError):
        session.verify()


@pytest.mark.parametrize(("url", "expected"), [
    ("http://login.sina.com.cn/sso/login.php?ticket=private", "https://login.sina.com.cn/sso/login.php?ticket=private"),
    ("https://passport.weibo.cn:443/sso/crossdomain?ticket=private", "https://passport.weibo.cn/sso/crossdomain?ticket=private"),
    ("http://passport.weibo.com:80/wbsso/login?ticket=private", "https://passport.weibo.com/wbsso/login?ticket=private"),
    ("https://M.WEIBO.CN/", "https://m.weibo.cn/"),
])
def test_official_legacy_urls_are_normalized_before_network(url, expected):
    assert login.official_url(url) == expected


@pytest.mark.parametrize("url", ["https://passport.weibo.com:80/", "http://passport.weibo.com:443/",
                                  "https://passport.weibo.com:bad/", "https://passport.weibo.com\\@evil.test/",
                                  "https://passport.weibo.com/\r\nCookie: secret", None])
def test_malformed_official_looking_addresses_remain_blocked(url):
    with pytest.raises(login.MobileLoginError):
        login.official_url(url)


def test_blocked_address_reports_only_origin_without_tickets_or_credentials():
    with pytest.raises(login.MobileLoginError) as error:
        login.official_url("https://user:private-password@unknown.weibo.com/private-path?ticket=private-ticket")
    assert "https://unknown.weibo.com" in str(error.value)
    assert "private" not in str(error.value)


def test_legacy_redirect_never_makes_an_http_request():
    from email.message import Message
    request = urllib.request.Request("https://passport.weibo.com/login")
    redirected = login._Redirects().redirect_request(request, None, 302, "", Message(),
        "http://login.sina.com.cn:80/sso/login.php?ticket=private")
    assert redirected.full_url == "https://login.sina.com.cn/sso/login.php?ticket=private"


def test_initial_request_uses_normalized_https_url():
    session = login.LoginSession()
    class Response:
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return b"OK"
        def geturl(self): return "https://passport.weibo.com/wbsso/login"
    class Opener:
        def open(self, request, **kwargs):
            assert request.full_url == "https://passport.weibo.com/wbsso/login?ticket=private"
            return Response()
    session.opener = Opener()
    session.request("http://passport.weibo.com/wbsso/login?ticket=private")


def test_sso_follows_static_official_links_only():
    session = login.LoginSession()
    seen = []
    def request(url, **kwargs):
        seen.append(url)
        if len(seen) == 1:
            return url, "text/html", b'<script>location.replace("https://passport.weibo.cn/login?a=1&amp;b=2")</script>'
        return url, "text/html", b'OK'
    session.request = request
    session.finish("https://passport.weibo.com/login?ticket=secret")
    assert seen[-1] == "https://passport.weibo.cn/login?a=1&b=2"
    with pytest.raises(login.MobileLoginError):
        list(session._navigation(b'location.href="https://evil.test/?ticket=secret"', login.PASSPORT))


@pytest.mark.parametrize(("url", "expected"), [
    ("/sso/v2/login?ticket=private", "https://passport.weibo.com/sso/v2/login?ticket=private"),
    ("//passport.weibo.cn/sso/crossdomain?ticket=private", "https://passport.weibo.cn/sso/crossdomain?ticket=private"),
    ("./login?ticket=private", "https://passport.weibo.com/sso/login?ticket=private"),
    ("http://login.sina.com.cn/sso/login.php?ticket=private", "https://login.sina.com.cn/sso/login.php?ticket=private"),
])
def test_sso_initial_url_has_browser_compatible_resolution_and_https(url, expected):
    session = login.LoginSession()
    seen = []
    def request(target, **kwargs):
        seen.append(target)
        return target, "text/html", b"OK"
    session.request = request
    session.finish(url)
    assert seen == [expected]


def test_authenticated_mobile_landing_does_not_follow_unrelated_app_link():
    session = login.LoginSession()
    set_cookie(session, "SUB", "mobile", ".weibo.cn")
    seen = []
    def request(url, **kwargs):
        seen.append(url)
        if url == login.MOBILE + "api/config":
            return url, "application/json", b'{"ok":1,"data":{"login":true,"uid":101,"st":"s"}}'
        return url, "text/html", b'<script>location.href="sinaweibo://browser?ticket=private"</script>'
    session.request = request
    session.finish("/sso/v2/login?ticket=private")
    assert seen == [login.PASSPORT + "/sso/v2/login?ticket=private", login.MOBILE + "api/config"]


def test_guest_cookie_does_not_skip_redirect_validation():
    session = login.LoginSession()
    set_cookie(session, "SUB", "guest", ".weibo.cn")
    def request(url, **kwargs):
        if url == login.MOBILE + "api/config":
            return url, "application/json", b'{"ok":1,"data":{"login":false}}'
        return url, "text/html", b'<script>location.href="https://evil.test/?ticket=private"</script>'
    session.request = request
    with pytest.raises(login.MobileLoginError):
        session.finish("/sso/v2/login?ticket=private")


def test_redirect_handler_never_copies_cookie_or_csrf_across_hosts():
    from email.message import Message
    request = urllib.request.Request("https://passport.weibo.com/login", headers={
        "Cookie": "SUB=secret", "X-CSRF-TOKEN": "csrf-secret"})
    redirect = login._Redirects().redirect_request(request, None, 302, "", Message(),
                                                   "https://m.weibo.cn/")
    assert not redirect.has_header("Cookie") and not redirect.has_header("X-csrf-token")
    with pytest.raises(login.MobileLoginError):
        login._Redirects().redirect_request(request, None, 302, "", Message(), "https://evil.test/")


def set_cookie(session, name, value, domain, path="/", expires=None, specified=True):
    session.jar.set_cookie(Cookie(0, name, value, None, False, domain, specified,
                                 domain.startswith("."), path, True, True, expires,
                                 expires is None, None, None, {}))


def test_export_only_cookies_actually_applicable_to_mobile_api():
    session = login.LoginSession()
    set_cookie(session, "SUB", "mobile", ".weibo.cn")
    set_cookie(session, "passport", "secret", "passport.weibo.com", specified=False)
    set_cookie(session, "other_path", "secret", ".weibo.cn", path="/other")
    set_cookie(session, "expired", "secret", ".weibo.cn", expires=1)
    set_cookie(session, "host_only", "secret", "weibo.cn", specified=False)
    assert session.mobile_cookie() == "SUB=mobile"


@pytest.mark.parametrize("data", [{"login": False, "uid": "101", "st": "guest"},
                                  {"login": True, "uid": "101"},
                                  {"login": True, "uid": "bad", "st": "s"}])
def test_mobile_config_must_confirm_real_login_uid_and_st(data):
    session = login.LoginSession()
    set_cookie(session, "SUB", "mobile", ".weibo.cn")
    session.request = lambda *a, **k: (login.MOBILE, "application/json", json.dumps({"ok": 1, "data": data}).encode())
    with pytest.raises(login.MobileLoginError):
        session.verify()


def test_verification_requires_sub_and_real_config():
    session = login.LoginSession()
    session.request = lambda *a, **k: (login.MOBILE, "application/json", b'{"ok":1,"data":{"login":true,"uid":101,"st":"s"}}')
    with pytest.raises(login.MobileLoginError):
        session.verify()
    set_cookie(session, "SUB", "mobile", ".weibo.cn")
    assert session.verify() == ("101", "SUB=mobile")


def test_qr_image_accepts_png_and_rejects_untrusted_content():
    session = login.LoginSession()
    assert session.qr_image("data:image/png;base64," + base64.b64encode(PNG).decode()).startswith("data:image/png;")
    with pytest.raises(login.MobileLoginError):
        session.qr_image("data:image/png;base64," + base64.b64encode(b"<svg>" ).decode())
    with pytest.raises(login.MobileLoginError):
        session.qr_image("https://evil.test/image.png")


def prepared_account():
    cfg = copy.deepcopy(core.DEFAULT_CONFIG)
    cfg["weibo"].update(fans_fans_uid="101", mtask_follow_enable=False,
                        mtask_hot_search_enable=True, cookie="SUB=desktop", mtask_cookie="SUB=old-mobile")
    core.CONFIG_PATH.write_text(json.dumps(cfg), encoding="utf-8")
    return login.login_context()


def test_save_current_account_keeps_desktop_cookie_options_and_selection():
    context = prepared_account()
    login.save_mobile_login("101", "SUB=new-mobile", context)
    assert accounts.active_account_id("signin_weibo") == context["account_id"]
    assert accounts.get_credentials("signin_weibo") == {"cookie": "SUB=desktop", "mtask_cookie": "SUB=new-mobile"}
    cfg = core.load_config()["weibo"]
    assert cfg["mtask_follow_enable"] is False and cfg["mtask_hot_search_enable"] is True
    assert cfg["mtask_cookie"] == "SUB=new-mobile" and cfg["fans_fans_uid"] == "101"


@pytest.mark.parametrize("change", ["uid", "selection", "credential", "delete"])
def test_changed_account_or_mismatched_uid_never_overwrites(change):
    context = prepared_account()
    uid = "101"
    if change == "uid":
        uid = "202"
    elif change == "selection":
        other = accounts.create_account("signin_weibo", "Other", {"cookie": "SUB=other"})
        accounts.activate_account("signin_weibo", other["id"])
    elif change == "credential":
        accounts.set_credentials("signin_weibo", {"cookie": "SUB=edited"})
    else:
        accounts.delete_account("signin_weibo", context["account_id"])
    before = accounts.STORE_PATH.read_bytes()
    with pytest.raises(login.MobileLoginError):
        login.save_mobile_login(uid, "SUB=new-mobile", context)
    assert accounts.STORE_PATH.read_bytes() == before


def test_no_existing_accounts_creates_verified_mobile_account():
    context = login.login_context()
    login.save_mobile_login("101", "SUB=mobile", context)
    assert accounts.get_credentials("signin_weibo") == {"mtask_cookie": "SUB=mobile"}
    assert core.load_config()["weibo"]["fans_fans_uid"] == "101"


def test_existing_unknown_identity_cannot_be_overwritten():
    context = prepared_account()
    context["expected_uid"] = ""
    with pytest.raises(login.MobileLoginError):
        login.save_mobile_login("101", "SUB=new-mobile", context)


def test_mobile_routes_never_expose_cookie_and_use_independent_manager(monkeypatch):
    from modules.signin import routes
    class Manager:
        def start(self): return True
        def cancel(self): return True
        def snapshot(self): return {"stage": "waiting", "msg": "扫码", "qr": "data:image/png;base64,AA"}
    monkeypatch.setattr(routes, "MOBILE_QR", Manager())
    assert routes.weibo_mobile_qr_login()["ok"]
    response = routes.weibo_mobile_qr_status()
    assert response.headers["cache-control"] == "no-store"
    assert "cookie" not in json.loads(response.body)
    assert routes.weibo_mobile_qr_cancel()["cancelled"]
