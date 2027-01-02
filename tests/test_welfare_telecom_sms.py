"""爱音乐短信登录状态机：临时配置、替身协议、禁止真实短信及网络。"""
import base64
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

from Crypto.Util.Padding import pad, unpad
import pytest
import requests

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import core, telecom, telecom_qr as qr, telecom_sms as sms

PHONE = "13800138000"
OTHER = "13900139000"
CODE = "654321"
SECRET = "private-sms-login-token"
TOKEN = "private-activity-token"


class Reply:
    def __init__(self, data=None, status=200, text="", headers=None):
        self.data, self.status_code, self.text = data, status, text
        self.headers = headers or {}

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(SECRET)


def decode_payload(kwargs):
    headers = kwargs["headers"]
    return json.loads(unpad(telecom._cipher(headers).decrypt(
        base64.b64decode(kwargs["params"]["formData"])), 16))


class HTTP:
    def __init__(self, post, get=None):
        self.headers = {}
        self.cookies = requests.cookies.RequestsCookieJar()
        self.post = Mock(side_effect=post)
        self.get = Mock(side_effect=get or (lambda *_a, **_kw: Reply(text="official activity")))
        self.close = Mock()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


@pytest.fixture
def flow(monkeypatch, tmp_path):
    for target, name in ((core, "HOME"), (core, "CONFIG_PATH")):
        monkeypatch.setattr(target, name, tmp_path if name == "HOME" else tmp_path / "config.json")
    for name in ("socket.socket.connect", "webbrowser.open", "subprocess.Popen"):
        monkeypatch.setattr(name, Mock(side_effect=AssertionError("external action forbidden")))
    monkeypatch.setattr(telecom, "_save_store", Mock(side_effect=AssertionError("unverified cache save")))
    sms._sessions.clear()
    sms._cooldowns.clear()
    initial = {"rainyun": {"accounts": "unrelated-account-secret"},
               "telecom": {"claim_enable": False}}
    core._write_json(core.CONFIG_PATH, initial)
    context = {"calls": [], "failures": {}, "mobile_hook": None, "activity_hook": None,
               "backUrl": sms.ACTIVITY + "&tokenCode=official-issued-code",
               "activity_phone": PHONE, "identity_phone": PHONE, "initial": initial}

    def mobile_post(url, **kwargs):
        payload = kwargs["params"] if url == sms.PROFILE else decode_payload(kwargs)
        context["calls"].append((url, payload, kwargs))
        if context["mobile_hook"]:
            context["mobile_hook"](url)
        if url in context["failures"]:
            failure = context["failures"][url]
            if isinstance(failure, Exception):
                raise failure
            if callable(failure):
                return failure(kwargs)
            return failure
        if url == sms.SEND:
            return Reply({"code": "0000"})
        if url == sms.CONFIRM:
            return Reply({"code": "0000", "result": SECRET, "backUrl": context["backUrl"]})
        if url == sms.PROFILE:
            return Reply({"data": {"userInfo": {"code": "0000"},
                "memberInfo": {"code": "0000"}, "volteUserInfo": {"returnCode": "0000"}}})
        raise AssertionError("unexpected mobile endpoint")

    def exchange_post(url, **kwargs):
        context["calls"].append((url, kwargs.get("json"), kwargs))
        assert url == qr.ACTIVITY_SSO
        if context["activity_hook"]:
            context["activity_hook"]("exchange")
        return context.get("exchange_reply") or Reply(
            {"returnCode": "0000", "token": TOKEN, "mobile": context["activity_phone"]})

    def independent_post(url, **kwargs):
        payload = kwargs.get("json") if url == qr.ACTIVITY_SSO else decode_payload(kwargs)
        context["calls"].append((url, payload, kwargs))
        if context["activity_hook"]:
            context["activity_hook"]("identity" if url == qr.ACTIVITY_SSO else "score")
        if url == qr.ACTIVITY_SSO:
            return Reply({"returnCode": "0000", "token": TOKEN, "mobile": context["identity_phone"]})
        assert url == telecom.BASE_URL + "/hapi/en/api"
        assert payload["apiName"] == "act/LaborApi/getOperationTotalScoreOrRemainingScore"
        return context.get("score_reply") or Reply(
            {"code": "0000", "data": {"totalScore": 12, "remainingScore": 8}})

    mobile = HTTP(mobile_post)
    mobile.cookies.set("user118100cn", "private-mobile-cookie", domain="m.imusic.cn", path="/")
    exchange, independent = HTTP(exchange_post), HTTP(independent_post)
    created = iter([mobile, exchange, independent])
    factory = Mock(side_effect=lambda: next(created))
    monkeypatch.setattr(requests, "Session", factory)
    context.update(mobile=mobile, exchange=exchange, independent=independent, factory=factory)
    yield context
    for state in sms._sessions.values():
        sms._close(state)
    sms._sessions.clear()
    sms._cooldowns.clear()


def sent():
    result = sms.send(PHONE, agreed=True)
    assert result["stage"] == "code_sent"
    return result


def no_secrets(result):
    raw = json.dumps(result, ensure_ascii=False)
    for value in (PHONE, CODE, SECRET, TOKEN, "private-mobile-cookie", "unrelated-account-secret"):
        assert value not in raw


def test_explicit_agreement_phone_and_config_validation_send_nothing(flow):
    for agreed in (False, None, 1, "true"):
        assert sms.send(PHONE, agreed=agreed)["stage"] == "error"
    for phone in (None, 13800138000, "123", "abcdefghijk", "1380013800x"):
        assert sms.send(phone, agreed=True)["stage"] == "error"
    core._write_json(core.CONFIG_PATH, {"telecom": {"sessions": "invalid-json"}})
    assert sms.send(PHONE, agreed=True)["stage"] == "error"
    flow["factory"].assert_not_called()


def test_official_send_and_confirmation_contract_then_independent_activity_readback(flow):
    request = sent()
    assert request["retry_after"] > 0 and 0 < request["expires_in"] <= 300
    assert request["expiry_scope"] == "local_session"
    assert request["retry_scope"] == "local_minimum"
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "success" and result["session_saved"] is True
    assert flow["calls"][0][1] == {"channelId": telecom.CHANNEL, "portal": "45",
                                      "mobile": PHONE, "msgType": "login"}
    assert flow["calls"][1][1] == {"channelId": telecom.CHANNEL, "portal": "45",
          "mobile": PHONE, "validCode": CODE, "msgType": "login",
          "backUrl": sms.ACTIVITY, "loginType": "1"}
    assert all(call[2]["allow_redirects"] is False for call in flow["calls"])
    assert flow["calls"][2][1] == {"portal": "45", "channelId": telecom.CHANNEL, "mobile": PHONE}
    assert flow["calls"][2][2]["headers"] == {"Authorization": "Bearer " + SECRET}
    assert flow["calls"][3][1] == {"portal": "45", "channelId": telecom.CHANNEL,
                                      "tokenCode": "official-issued-code"}
    for url, _payload, kwargs in flow["calls"]:
        if url.startswith(telecom.BASE_URL):
            assert SECRET not in str(kwargs)
    assert flow["exchange"].cookies.get("user118100cn") is None
    assert flow["independent"].cookies.get("user118100cn") is None
    accounts = telecom.parse_accounts(core.load_config("telecom"))
    assert accounts == [{"phone": PHONE, "token": TOKEN}]
    assert core.load_config("telecom")["claim_enable"] is False
    assert core._read_json(core.CONFIG_PATH)["rainyun"] == flow["initial"]["rainyun"]
    state = sms._sessions[request["key"]]
    assert state.closed and state.committed and not state.phone and not state.baseline
    no_secrets(result)
    previous = len(flow["calls"])
    repeated = sms.confirm(request["key"], CODE)
    assert {key: repeated[key] for key in ("stage", "session_saved", "who")} == {
        key: result[key] for key in ("stage", "session_saved", "who")}
    assert len(flow["calls"]) == previous


def test_encrypted_response_uses_existing_protocol(flow):
    def encrypted(kwargs):
        headers = kwargs["headers"]
        raw = json.dumps({"code": "0000"}).encode()
        text = base64.b64encode(telecom._cipher(headers, True).encrypt(pad(raw, 16))).decode()
        return Reply(text)
    flow["failures"][sms.SEND] = encrypted
    assert sent()["stage"] == "code_sent"
    assert flow["mobile"].headers["Content-Type"] == "application/json;charset=UTF-8"


@pytest.mark.parametrize("kind", ["timeout", "http", "format", "identity", "challenge", "business"])
def test_profile_failure_never_follows_callback_or_saves(flow, kind):
    request = sent()
    profile = {"data": {"userInfo": {"code": "0000", "mobile": OTHER},
                          "memberInfo": {}, "volteUserInfo": {}}}
    failure = {"timeout": requests.ReadTimeout(SECRET), "http": Reply(status=403),
               "format": Reply({"code": "0000"}), "identity": Reply(profile),
               "challenge": Reply({"captchaToken": SECRET}),
               "business": Reply({"code": "0007", "message": SECRET})}[kind]
    flow["failures"][sms.PROFILE] = failure
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] in {"error", "unknown"}
    assert result["diagnostics"]["step"] == "profile"
    flow["mobile"].get.assert_not_called()
    assert flow["factory"].call_count == 1
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]
    count = len(flow["calls"])
    sms.confirm(request["key"], CODE)
    assert len(flow["calls"]) == count
    no_secrets(result)


def test_profile_rotation_stays_in_memory_and_legitimate_parent_cookie_reaches_activity(flow):
    request = sent()
    flow["backUrl"] = sms.ACTIVITY
    def profile_response(_kwargs):
        flow["mobile"].cookies.set("user118100cn", "shared-after-profile", domain=".imusic.cn", path="/")
        return Reply({"data": {"userInfo": {"code": "0000", "mobile": PHONE},
             "memberInfo": {}, "volteUserInfo": {}}}, headers={"Authorization": "rotated-mobile-bearer"})
    flow["failures"][sms.PROFILE] = profile_response
    original_get = flow["mobile"].get.side_effect
    def callback_get(*args, **kwargs):
        assert sms._sessions[request["key"]].mobile_token == "Bearer rotated-mobile-bearer"
        assert "Authorization" not in flow["mobile"].headers
        return original_get(*args, **kwargs)
    flow["mobile"].get.side_effect = callback_get
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "success"
    assert flow["exchange"].cookies.get("user118100cn") == "shared-after-profile"
    assert not sms._sessions[request["key"]].mobile_token
    assert "rotated-mobile-bearer" not in json.dumps(result)
    for url, _payload, kwargs in flow["calls"]:
        if url.startswith(telecom.BASE_URL):
            assert SECRET not in str(kwargs) and "rotated-mobile-bearer" not in str(kwargs)


@pytest.mark.parametrize("top", [{}, {"code": "1001"}, {"returnCode": "1001"}])
def test_profile_child_service_failure_does_not_invent_whole_login_failure(flow, top):
    request = sent()
    flow["failures"][sms.PROFILE] = Reply({**top, "data": {"userInfo": {"code": "1001"},
        "memberInfo": {"code": "1002"}, "volteUserInfo": {"returnCode": "1003", "ringStatus": 99}}})
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "success"
    assert flow["factory"].call_count == 3


@pytest.mark.parametrize("step", ["send", "confirm"])
@pytest.mark.parametrize("kind", ["timeout", "tls", "http", "format"])
def test_unknown_results_are_redacted_terminal_and_not_replayed(flow, step, kind):
    failure = {"timeout": requests.ReadTimeout(SECRET), "tls": requests.exceptions.SSLError(SECRET),
               "http": Reply(status=412, text=SECRET), "format": Reply({"unexpected": SECRET})}[kind]
    request = sent() if step == "confirm" else None
    flow["failures"][sms.CONFIRM if request else sms.SEND] = failure
    result = sms.confirm(request["key"], CODE) if request else sms.send(PHONE, agreed=True)
    key = request["key"] if request else result["key"]
    assert result["stage"] == "unknown"
    assert result["diagnostics"]["error_type"] == {"timeout": "read_timeout", "tls": "tls",
                                                              "http": "http_status", "format": "format"}[kind]
    assert ("HTTP 412" in result["msg"]) is (kind == "http")
    count = len(flow["calls"])
    assert sms.confirm(key, CODE)["stage"] == "unknown"
    assert sms.send(PHONE, agreed=True)["stage"] == "error"
    assert len(flow["calls"]) == count
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]
    no_secrets(result)


@pytest.mark.parametrize("payload", [{"code": "-0099", "desc": SECRET},
    {"code": "0000", "captchaUrl": SECRET},
    {"code": "0000", "result": {"needVerify": True, "url": SECRET}}])
def test_challenges_and_business_rejection_stop_without_further_requests(flow, payload):
    flow["failures"][sms.SEND] = Reply(payload)
    result = sms.send(PHONE, agreed=True)
    assert result["stage"] == "error"
    assert len(flow["calls"]) == 1
    assert sms.confirm(result["key"], CODE)["stage"] == "error"
    no_secrets(result)


def test_cancel_preserves_cooldown_and_prevents_late_send_acceptance(flow):
    def cancel_during_send(url):
        assert url == sms.SEND
        sms.cancel(next(iter(sms._sessions)))
    flow["mobile_hook"] = cancel_during_send
    result = sms.send(PHONE, agreed=True)
    assert result["stage"] == "cancelled"
    assert sms.send(PHONE, agreed=True)["retry_after"] > 0
    assert len(flow["calls"]) == 1


@pytest.mark.parametrize("step", ["confirm", "score"])
def test_cancel_during_verification_prevents_save(flow, step):
    request = sent()
    if step == "confirm":
        flow["mobile_hook"] = lambda _url: sms.cancel(request["key"])
    else:
        flow["activity_hook"] = lambda where: sms.cancel(request["key"]) if where == "score" else None
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "cancelled"
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]


def test_phone_send_is_reserved_during_inflight_send_and_confirm(flow):
    entered, release = threading.Event(), threading.Event()
    def block(_url):
        entered.set()
        assert release.wait(3)
    flow["mobile_hook"] = block
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(sms.send, PHONE, agreed=True)
        assert entered.wait(3)
        assert sms.send(PHONE, agreed=True)["stage"] == "error"
        assert len(flow["calls"]) == 1
        release.set()
        request = first.result(timeout=3)
    entered.clear()
    release.clear()
    # Passing the local cooldown does not allow a new send during confirmation.
    sms._cooldowns.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(sms.confirm, request["key"], CODE)
        assert entered.wait(3)
        assert sms.send(PHONE, agreed=True)["stage"] == "error"
        assert sms.confirm(request["key"], CODE)["stage"] == "verifying"
        assert len(flow["calls"]) == 2
        release.set()
        assert first.result(timeout=3)["stage"] == "success"


@pytest.mark.parametrize("seconds,stage", [(121, "success"), (301, "expired")])
def test_sms_five_minute_expiry_is_independent_of_qr_ttl(flow, monkeypatch, seconds, stage):
    request = sent()
    now = sms.time.monotonic()
    monkeypatch.setattr(sms.time, "monotonic", lambda: now + seconds)
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == stage
    if stage == "expired":
        assert len(flow["calls"]) == 1
        assert core._read_json(core.CONFIG_PATH) == flow["initial"]


@pytest.mark.parametrize("back", [None, "", "https://evil.example/" + SECRET,
    "https://m.imusic.cn/", "https://ai.imusic.cn.evil.example/", "https://ai.imusic.cn:444/"])
def test_missing_or_untrusted_activity_bridge_never_saves(flow, back):
    request = sent()
    flow["backUrl"] = back
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] in {"error", "bridge_missing"}
    flow["mobile"].get.assert_not_called()
    assert flow["factory"].call_count == 1
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]
    no_secrets(result)


def test_plain_activity_page_without_issued_credential_is_bridge_missing(flow):
    request = sent()
    flow["backUrl"] = sms.ACTIVITY
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "bridge_missing"
    assert flow["factory"].call_count == 1
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]


def test_explicit_shared_parent_cookie_authorizes_activity_without_cross_domain_copy(flow):
    request = sent()
    flow["backUrl"] = sms.ACTIVITY
    flow["mobile"].cookies.set("user118100cn", "private-shared-cookie", domain=".imusic.cn", path="/")
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "success"
    assert flow["calls"][3][1] == {"portal": "45", "channelId": telecom.CHANNEL,
                                      "user118100cn": "user118100cn"}
    assert flow["exchange"].cookies.get("user118100cn") == "private-shared-cookie"
    assert "private-shared-cookie" not in json.dumps(result)


@pytest.mark.parametrize("domain,specified,path", [("m.imusic.cn", False, "/"),
    ("m.imusic.cn", True, "/"), ("imusic.cn", False, "/"), (".imusic.cn", True, "/vapi"),
    (".189.cn", True, "/")])
def test_mobile_host_only_unrelated_and_path_restricted_cookies_do_not_form_activity_identity(
        flow, domain, specified, path):
    request = sent()
    flow["backUrl"] = sms.ACTIVITY
    flow["mobile"].cookies.clear()
    cookie = requests.cookies.create_cookie("user118100cn", SECRET, domain=domain, path=path)
    cookie.domain_specified = specified
    flow["mobile"].cookies.set_cookie(cookie)
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "bridge_missing"
    assert flow["factory"].call_count == 1
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]
    no_secrets(result)


@pytest.mark.parametrize("failure", ["exchange_identity", "independent_identity", "score"])
def test_independent_identity_and_score_are_required_before_save(flow, failure):
    request = sent()
    if failure == "exchange_identity":
        flow["activity_phone"] = OTHER
        flow["identity_phone"] = OTHER
    elif failure == "independent_identity":
        flow["identity_phone"] = OTHER
    else:
        flow["score_reply"] = Reply({"returnCode": "0000", "data": {}})
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "error"
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]
    no_secrets(result)


def test_changed_same_phone_config_is_not_overwritten(flow):
    request = sent()
    core.save_config("telecom", {"sessions": json.dumps([{"phone": PHONE, "token": "new-manual"}])})
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "error"
    assert telecom.parse_accounts(core.load_config("telecom"))[0]["token"] == "new-manual"


def test_silent_save_loss_does_not_report_success(flow, monkeypatch):
    request = sent()
    save = Mock(return_value={"has_sessions": True})
    monkeypatch.setattr(core, "save_config", save)
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "error"
    assert not sms._sessions[request["key"]].committed
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]
    no_secrets(result)


def test_cancel_before_config_commit_prevents_late_save(flow, monkeypatch):
    request = sent()
    entered = threading.Event()
    original = qr._save_account
    def save(*args, **kwargs):
        entered.set()
        return original(*args, **kwargs)
    monkeypatch.setattr(qr, "_save_account", save)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with core._lock:
            verifying = pool.submit(sms.confirm, request["key"], CODE)
            assert entered.wait(3)
            cancelling = pool.submit(sms.cancel, request["key"])
            assert sms._sessions[request["key"]].cancelled.wait(3)
        assert verifying.result(timeout=3)["stage"] == "cancelled"
        assert cancelling.result(timeout=3)["stage"] == "cancelled"
    assert core._read_json(core.CONFIG_PATH) == flow["initial"]


def test_cancel_after_commit_started_waits_for_confirmed_success(flow, monkeypatch):
    request = sent()
    state = sms._sessions[request["key"]]
    entered, release = threading.Event(), threading.Event()

    class ObservedGate:
        def __init__(self):
            self.lock = threading.RLock()
            self.count_lock = threading.Lock()
            self.attempts = 0
            self.cancel_waiting = threading.Event()

        def __enter__(self):
            with self.count_lock:
                self.attempts += 1
                if self.attempts == 2:
                    self.cancel_waiting.set()
            self.lock.acquire()
            return self

        def __exit__(self, *_):
            self.lock.release()

    state.commit_gate = ObservedGate()
    original = core.save_config
    def paused_save(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(core, "save_config", paused_save)
    with ThreadPoolExecutor(max_workers=2) as pool:
        verifying = pool.submit(sms.confirm, request["key"], CODE)
        assert entered.wait(3)
        cancelling = pool.submit(sms.cancel, request["key"])
        assert state.commit_gate.cancel_waiting.wait(3)
        assert not state.cancelled.is_set() and not cancelling.done()
        release.set()
        result = verifying.result(timeout=3)
        assert result["stage"] == "success"
        cancelled = cancelling.result(timeout=3)
        assert cancelled["stage"] == result["stage"]
        assert cancelled["session_saved"] is True and cancelled["who"] == result["who"]
    assert state.committed
    assert telecom.parse_accounts(core.load_config("telecom"))[0]["token"] == TOKEN


def test_late_other_account_and_options_are_preserved(flow):
    original = [{"phone": PHONE, "token": "old-token", "remark": "keep"}]
    core.save_config("telecom", {"sessions": json.dumps(original)})
    request = sent()
    core.save_config("telecom", {"sessions": json.dumps(original + [{"phone": OTHER, "token": "other-token"}]),
                                  "draw_enable": True})
    result = sms.confirm(request["key"], CODE)
    assert result["stage"] == "success"
    config = core.load_config("telecom")
    saved = json.loads(config["sessions"])
    assert saved[0]["remark"] == "keep" and saved[0]["token"] == TOKEN
    assert saved[1] == {"phone": OTHER, "token": "other-token"}
    assert config["draw_enable"] is True and config["claim_enable"] is False


@pytest.mark.parametrize("code", [None, 123456, "123", "1234567", "12x456"])
def test_invalid_verification_codes_do_not_consume_confirm_request(flow, code):
    request = sent()
    assert sms.confirm(request["key"], code)["stage"] == "error"
    assert len(flow["calls"]) == 1
    assert sms._sessions[request["key"]].stage == "code_sent"


def test_cancel_retains_unknown_key_and_does_not_resubmit(flow):
    assert sms.confirm("unknown", CODE)["stage"] == "expired"
    assert sms.cancel("unknown")["stage"] == "cancelled"
    assert not flow["calls"]
