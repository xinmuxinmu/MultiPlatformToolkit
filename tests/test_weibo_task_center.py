"""HTTP-only task-center verification, using isolated state and a fake server."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.signin import core
from modules.signin import task_center as tc
OFFLINE_HTTP_REQUEST = tc.http_request


@pytest.fixture(autouse=True)
def no_live_devices_or_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Offline tests must not access the network or launch a browser")
    monkeypatch.setattr(core, "request", blocked)
    monkeypatch.setattr(core, "launch_browser", blocked)
    monkeypatch.setattr(core, "browser_session", blocked)
    monkeypatch.setattr(tc, "http_request", blocked)
    monkeypatch.setattr(tc, "external_visit_request", blocked)


def task(tid="1", ename="daily_answer", status=0, done=0, total=1, **extra):
    return dict(id=tid, ename=ename, name=ename, status=status, num=total, num_done=done, **extra)


class Server:
    def __init__(self, rows=None):
        self.rows = deepcopy(rows if rows is not None else [task()])
        self.calls = []
        self.day = "2026-12-29"
        self.on_claim = None
        self.on_signin = None
        self.on_follow = None
        self.on_browse = None
        self.on_like = None
        self.on_complete = None
        self.posts = [
            {"id": "401", "liked": True, "user": {"id": "101"}},
            {"id": "402", "liked": False, "user": {"id": "900"}},
            {"id": "403", "liked": False, "user": {"id": "102"}},
            {"id": "404", "liked": False, "user": {"id": "103"}},
        ]
        self.assets = {}
        self.read_failure = False
        self.signin = {"show": 0, "signin_202612": {"list": [
            {"date": "2026-12-28", "is_signed": True},
            {"date": self.day, "is_today": True, "is_signed": True},
        ]}}
        self.recommended = [
            {"user": {"id": "101", "following": True}},
            {"user": {"id": "900", "following": False}},
            {"user": {"id": "102", "following": False}},
            {"user": {"id": "102", "following": False}},
            {"user": {"id": "103", "following": False}},
        ]

    def __call__(self, url, method="GET", headers=None, data=None, timeout=30):
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        self.calls.append(dict(path=parsed.path, query=query, method=method, data=data, headers=headers))
        assert parsed.netloc == "m.weibo.cn"
        payload = {}
        if parsed.path == "/api/config":
            payload = {"login": True, "uid": "900", "st": "private-session"}
        elif parsed.path == "/c/checkin/getTask":
            if self.read_failure:
                raise TimeoutError("SUB=private-cookie https://private.invalid/?st=private-session")
            payload = {"task_date": self.day, "actions": {"daily": deepcopy(self.rows)}}
        elif parsed.path == "/c/checkin":
            if self.on_signin:
                self.on_signin()
            return 200, {}, "<html>real entry</html>"
        elif parsed.path == "/c/checkin/ug/v2/signin/signin":
            payload = {"sign_in": self.signin, "header": self.assets}
        elif parsed.path == "/c/checkin/ug/score/claim":
            if self.on_claim:
                self.on_claim(query["action_id"][0])
        elif parsed.path == "/api/friendships/create":
            if self.on_follow:
                self.on_follow(data["uid"])
        elif parsed.path == "/api/container/getIndex":
            if query.get("containerid") == ["231093_-_selfrecomm"]:
                payload = {"cards": [{"card_group": self.recommended}]}
            elif query.get("containerid") == ["like-feed"]:
                payload = {"cards": [{"mblog": deepcopy(p)} for p in self.posts]}
            else:
                payload = {"cards": [{"card_group": [{
                    "desc": "实时热词", "scheme": "sinaweibo://searchall?q=real-topic",
                }]}]}
        elif parsed.path == "/search":
            if self.on_browse:
                self.on_browse(query)
            return 200, {}, "<html>real topic</html>"
        elif parsed.path == "/statuses/show":
            payload = deepcopy(next(p for p in self.posts if p["id"] == query["id"][0]))
        elif parsed.path == "/api/attitudes/create":
            next(p for p in self.posts if p["id"] == data["id"])["liked"] = True
            if self.on_like:
                self.on_like(data["id"])
        elif parsed.path == "/c/checkin/ug/external/task/complete":
            if self.on_complete:
                self.on_complete(data)
        else:
            raise AssertionError("Unexpected request: " + parsed.path)
        return 200, {}, json.dumps({"ok": 1, "data": payload})


def runner(tmp_path, server, **settings):
    cfg = {"mtask_cookie": "SUB=private-cookie", "mtask_hot_search_enable": False}
    cfg.update(settings)
    return tc.TaskCenter(cfg, transport=server, pending_path=tmp_path / "pending.json")


def test_missing_all_cookies_stops_before_http(tmp_path):
    with pytest.raises(tc.TaskCenterError, match="含 SUB"):
        tc.TaskCenter({}, pending_path=tmp_path / "pending.json")


def test_desktop_cookie_can_be_reused_after_mobile_auth_verification(tmp_path):
    server = Server([task(status=2, done=1)])
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    cfg = {"cookie": "SUB=desktop-value", "mtask_hot_search_enable": False}
    client = tc.TaskCenter(cfg, transport=server, pending_path=tmp_path / "pending.json")
    report = client.run(execute=True)
    assert report["cookie_source"] == "desktop"
    assert report["login_verified"]
    assert report["verified_claims"] == ["1"]
    assert cfg.get("mtask_cookie") is None
    assert "desktop-value" not in json.dumps(report)


def test_desktop_auth_rejection_never_requests_signin_or_tasks(tmp_path):
    calls = []

    def logged_out(url, **kwargs):
        calls.append(urlparse(url).path)
        return 200, {}, '{"ok": 1, "data": {"login": false, "st": "guest-session"}}'

    client = tc.TaskCenter({"cookie": "SUB=desktop-value"}, transport=logged_out,
                           pending_path=tmp_path / "pending.json")
    with pytest.raises(tc.TaskCenterError, match="当前电脑 Cookie.*未被"):
        client.run(execute=True)
    assert calls == ["/api/config"]
    assert not (tmp_path / "pending.json").exists()


def test_dedicated_mobile_cookie_keeps_priority_over_desktop(tmp_path):
    server = Server()
    client = runner(tmp_path, server, cookie="SUB=other-desktop-account")
    report = client.run()
    assert report["cookie_source"] == "mobile"
    assert all("other-desktop-account" not in c["headers"]["Cookie"] for c in server.calls)


def test_mobile_cookie_jar_honors_server_refresh_and_domain_scope():
    from email.message import Message

    session = tc.MobileSession({"SUB": "saved-value"})
    request = tc.urllib.request.Request(tc.BASE + "/api/config")

    class Response:
        def info(self):
            message = Message()
            message.add_header("Set-Cookie", "SUB=server-refreshed; Domain=.weibo.cn; Path=/; Secure")
            message.add_header("Set-Cookie", "MLOGIN=1; Domain=.weibo.cn; Path=/; Secure")
            return message

    session.jar.extract_cookies(Response(), request)
    session.jar.add_cookie_header(request)
    assert "SUB=server-refreshed" in request.get_header("Cookie")
    assert "saved-value" not in request.get_header("Cookie")
    for url in ("https://elsewhere.invalid/", "https://weibo.com/", "http://m.weibo.cn/"):
        other = tc.urllib.request.Request(url)
        session.jar.add_cookie_header(other)
        assert other.get_header("Cookie") is None


def test_inspect_only_reads_and_lists_external_and_claimable_tasks(tmp_path):
    server = Server([task(status=2, done=1)])
    original = server.__call__

    def transport(url, **kwargs):
        status, headers, body = original(url, **kwargs)
        if urlparse(url).path.endswith("getTask"):
            body = json.loads(body)
            body["data"]["actions"]["external"] = [task("2", "fishery"), task(status=2, done=1)]
            body = json.dumps(body)
        return status, headers, body

    client = runner(tmp_path, transport)
    report = client.run()
    assert [call["path"] for call in server.calls] == ["/api/config", "/c/checkin/getTask"]
    assert len(report["items"]) == 2
    assert report["counts"]["claimable"] == 1
    assert report["items"][1]["group"] == "external"
    assert not report["complete"]
    assert not (tmp_path / "pending.json").exists()


def test_claim_requires_independent_state_change_and_does_not_replay(tmp_path):
    server = Server([task(status=2, done=1)])
    first = runner(tmp_path, server).run(execute=True)
    assert first["verified_claims"] == []
    assert first["counts"]["claimable"] == 1
    second = runner(tmp_path, server).run(execute=True)
    assert second["verified_claims"] == []
    assert sum(call["path"].endswith("/claim") for call in server.calls) == 1
    assert "待确认" in second["items"][0]["reason"]


def test_rejected_claim_with_unchanged_readback_allows_later_retry(tmp_path):
    server = Server([task(status=2, done=1)])
    original = server.__call__
    reject_once = {"pending": True}

    def transport(url, **kwargs):
        if urlparse(url).path == "/c/checkin/ug/score/claim" and reject_once["pending"]:
            reject_once["pending"] = False
            return 200, {}, json.dumps({"ok": 0, "errno": 0, "msg": "操作太频繁"})
        return original(url, **kwargs)

    first = runner(tmp_path, transport).run(execute=True)
    assert first["verified_claims"] == []
    assert first["counts"]["claimable"] == 1
    assert any("操作太频繁" in error for error in first["errors"])
    assert "明确拒绝" in first["items"][0]["reason"]
    assert "待确认" not in first["items"][0]["reason"]
    assert json.loads((tmp_path / "pending.json").read_text("utf-8")) == {}

    server.on_claim = lambda tid: server.rows[0].update(status=3)
    second = runner(tmp_path, transport).run(execute=True)
    assert second["verified_claims"] == ["1"]
    assert second["counts"]["claimed"] == 1


def test_timeout_after_server_commit_is_confirmed_without_retry(tmp_path):
    server = Server([task(status=2, done=1)])

    def commit(tid):
        server.rows[0]["status"] = 3
        raise TimeoutError("private-cookie")

    server.on_claim = commit
    report = runner(tmp_path, server).run(execute=True)
    assert report["verified_claims"] == ["1"]
    assert report["counts"]["claimed"] == 1
    assert json.loads((tmp_path / "pending.json").read_text("utf-8")) == {}
    assert "private-cookie" not in json.dumps(report)


def test_later_read_failure_preserves_previously_confirmed_claim(tmp_path):
    server = Server([task("1", status=2, done=1), task("2", status=2, done=1)])

    def claim(tid):
        if tid == "1":
            server.rows[0]["status"] = 3
        else:
            server.read_failure = True

    server.on_claim = claim
    report = runner(tmp_path, server).run(execute=True)
    assert report["verified_claims"] == ["1"]
    assert report["counts"] == {"pending": 0, "completed": 0, "claimable": 1, "claimed": 1}
    assert not report["readback_ok"]
    assert report["errors"]


def test_rollover_never_credits_same_id_from_new_task_day(tmp_path):
    server = Server([task(status=2, done=1)])

    def rollover(tid):
        server.day = "2026-12-30"
        server.rows[0]["status"] = 3

    server.on_claim = rollover
    report = runner(tmp_path, server).run(execute=True)
    assert report["task_day"] == "2026-12-29"
    assert report["verified_claims"] == []
    assert report["items"][0]["state"] == "claimable"
    assert not report["readback_ok"]


def test_disabled_follow_and_native_tasks_never_cause_public_writes(tmp_path):
    server = Server([task(ename="follow", total=2), task("2", "repost"), task("3", "liveshow")])
    report = runner(tmp_path, server, mtask_follow_enable=False).run(execute=True)
    assert not any(call["method"] == "POST" for call in server.calls)
    assert report["counts"]["pending"] == 3
    assert "已关闭" in report["items"][0]["reason"]


def test_follow_skips_existing_self_duplicates_and_verifies_each_change(tmp_path):
    server = Server([task(ename="follow", total=2)])

    def follow(uid):
        server.rows[0]["num_done"] += 1
        if server.rows[0]["num_done"] == 2:
            server.rows[0]["status"] = 2

    server.on_follow = follow
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = runner(tmp_path, server, mtask_follow_enable=True).run(execute=True)
    assert [call["data"]["uid"] for call in server.calls if call["method"] == "POST"] == ["102", "103"]
    assert report["verified_claims"] == ["1"]


def test_follow_without_progress_stops_and_is_not_replayed(tmp_path):
    server = Server([task(ename="follow", total=2)])
    first = runner(tmp_path, server, mtask_follow_enable=True).run(execute=True)
    second = runner(tmp_path, server, mtask_follow_enable=True).run(execute=True)
    assert sum(call["method"] == "POST" for call in server.calls) == 1
    assert first["counts"]["pending"] == second["counts"]["pending"] == 1


def test_hot_search_uses_server_schemes_and_preserves_token_without_fake_events(tmp_path):
    scheme = "sinaweibo://cardlist?containerid=106003type%3D25&extparam=token%3Da%252Bb%26from%3Dtask"
    server = Server([task(ename="hot_search", scheme=scheme)])

    def browse(query):
        server.rows[0].update(status=2, num_done=1)

    server.on_browse = browse
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = runner(tmp_path, server, mtask_hot_search_enable=True).run(execute=True)
    browsed = next(call for call in server.calls if call["path"] == "/search")
    assert browsed["query"]["extparam"] == ["token=a%2Bb&from=task"]
    assert browsed["query"]["q"] == ["real-topic"]
    assert report["verified_claims"] == ["1"]
    assert not any(call["method"] == "POST" for call in server.calls)


def test_hot_http_success_without_task_progress_is_pending(tmp_path):
    server = Server([task(ename="hot_search", scheme="sinaweibo://cardlist?containerid=real")])
    report = runner(tmp_path, server, mtask_hot_search_enable=True).run(execute=True)
    assert report["verified_claims"] == []
    assert report["counts"]["pending"] == 1
    assert "未确认" in report["items"][0]["reason"]


def test_hot_rejection_does_not_prevent_other_free_rewards(tmp_path):
    server = Server([task(ename="hot_search", scheme="sinaweibo://cardlist?containerid=real"),
                     task("2", status=2, done=1)])
    server.on_claim = lambda tid: server.rows[1].update(status=3)

    def transport(url, **kwargs):
        if urlparse(url).path == "/api/container/getIndex":
            return 200, {}, '{"ok": 0, "msg": "not available"}'
        return server(url, **kwargs)

    report = runner(tmp_path, transport, mtask_hot_search_enable=True).run(execute=True)
    assert report["verified_claims"] == ["2"]
    assert report["counts"]["pending"] == 1
    assert report["errors"]


def test_already_claimed_button_is_never_submitted_again(tmp_path):
    server = Server([task(status=2, done=1, button_name="已领取")])
    report = runner(tmp_path, server).run(execute=True)
    assert not any(call["path"].endswith("/claim") for call in server.calls)
    assert report["verified_claims"] == []
    assert "不一致" in report["items"][0]["reason"]


def test_signin_never_uses_first_calendar_entry_or_hidden_button_as_success(tmp_path):
    server = Server()
    server.signin = {"show": 0, "signin_202512": {"list": [
        {"date": "2025-12-29", "is_signed": True},
    ]}, "signin_202612": {"list": [
        {"date": "2026-12-28", "is_signed": True},
        {"date": "2026-12-29", "is_signed": False},
    ]}}
    report = runner(tmp_path, server).run(execute=True)
    assert report["signin"]["state"] == "unconfirmed"
    assert not report["signin"]["reward_confirmed"]
    assert sum(call["path"] == "/c/checkin" for call in server.calls) == 1


def test_already_signed_day_only_reads_status_and_assets(tmp_path):
    server = Server()
    report = runner(tmp_path, server).run(execute=True)
    assert not any(call["path"] == "/c/checkin" for call in server.calls)
    assert report["signin"]["state"] == "confirmed"
    assert report["signin"]["entry_attempted"] is False
    assert report["signin"]["state_changed"] is False
    assert report["signin"]["reward_confirmed"] is False


def test_new_signin_reads_asset_baseline_before_entry_and_verifies_after(tmp_path):
    server = Server()
    today = server.signin["signin_202612"]["list"][1]
    today["is_signed"] = False
    server.assets = {"points": {"value": "100"}}

    def sign():
        today["is_signed"] = True
        server.assets["points"]["value"] = "108"

    server.on_signin = sign
    report = runner(tmp_path, server).run(execute=True)
    assert report["assets_before"] == {"points": "100"}
    assert report["assets_after"] == {"points": "108"}
    assert report["asset_changes"] == {"points": "8"}
    assert report["signin"]["state"] == "confirmed"
    assert report["signin"]["state_changed"] is True
    assert report["signin"]["reward_confirmed"] is False
    assert sum(call["path"] == "/c/checkin" for call in server.calls) == 1
    assert json.loads((tmp_path / "pending.json").read_text("utf-8")) == {}


def test_unconfirmed_signin_is_not_replayed_on_same_day(tmp_path):
    server = Server()
    server.signin["signin_202612"]["list"][1]["is_signed"] = False
    first = runner(tmp_path, server).run(execute=True)
    second = runner(tmp_path, server).run(execute=True)
    assert first["signin"]["state"] == second["signin"]["state"] == "unconfirmed"
    assert first["signin"]["entry_attempted"] is True
    assert second["signin"]["entry_attempted"] is False
    assert "待确认" in second["signin"]["reason"]
    assert sum(call["path"] == "/c/checkin" for call in server.calls) == 1


def test_timed_out_signin_is_resolved_by_readback_without_reloading_entry(tmp_path):
    server = Server()
    today = server.signin["signin_202612"]["list"][1]
    today["is_signed"] = False

    def sign_then_timeout():
        today["is_signed"] = True
        raise TimeoutError("private-session")

    server.on_signin = sign_then_timeout
    first = runner(tmp_path, server).run(execute=True)
    second = runner(tmp_path, server).run(execute=True)
    assert first["signin"]["state"] == second["signin"]["state"] == "confirmed"
    assert first["signin"]["state_changed"] is True
    assert sum(call["path"] == "/c/checkin" for call in server.calls) == 1
    assert json.loads((tmp_path / "pending.json").read_text("utf-8")) == {}
    assert "private-session" not in json.dumps(first)


def test_signin_rollover_keeps_old_day_pending_and_does_not_claim_next_day_success(tmp_path):
    server = Server()
    today = server.signin["signin_202612"]["list"][1]
    today["is_signed"] = False

    def rollover():
        server.day = "2026-12-30"
        today.update(is_signed=True, date=server.day)

    server.on_signin = rollover
    report = runner(tmp_path, server).run(execute=True)
    assert report["task_day"] == "2026-12-29"
    assert report["signin"]["state"] == "unconfirmed"
    assert report["verified_claims"] == []
    pending = json.loads((tmp_path / "pending.json").read_text("utf-8"))
    assert "900|2026-12-29|__signin__|signin" in pending


def test_redirect_never_forwards_cookie_to_external_host():
    req = tc.urllib.request.Request(tc.BASE + "/c/checkin", headers={"Cookie": "SUB=private"})
    with pytest.raises(tc.TaskCenterError, match="未转发 Cookie"):
        tc._LocalRedirects().redirect_request(req, None, 302, "Found", {}, "https://elsewhere.invalid/")


def test_mismatched_account_stops_before_task_access(tmp_path):
    server = Server()
    with pytest.raises(tc.TaskCenterError, match="UID 不一致"):
        runner(tmp_path, server, fans_fans_uid="another-account").run(execute=True)
    assert len(server.calls) == 1


def test_delayed_follow_progress_is_reconciled_before_continuing(tmp_path):
    server = Server([task(ename="follow", total=2)])
    runner(tmp_path, server, mtask_follow_enable=True).run(execute=True)
    server.rows[0]["num_done"] = 1
    server.recommended = [{"user": {"id": "103"}}]

    def follow(uid):
        server.rows[0].update(num_done=2, status=2)

    server.on_follow = follow
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = runner(tmp_path, server, mtask_follow_enable=True).run(execute=True)
    assert report["verified_claims"] == ["1"]
    assert sum(call["method"] == "POST" for call in server.calls) == 2


def test_missing_task_after_claim_preserves_last_confirmed_snapshot(tmp_path):
    server = Server([task(status=2, done=1)])
    server.on_claim = lambda tid: server.rows.clear()
    report = runner(tmp_path, server).run(execute=True)
    assert report["items"][0]["state"] == "claimable"
    assert report["verified_claims"] == []
    assert not report["readback_ok"]


def test_weibo_integration_ignores_old_whole_step_daily_cache(monkeypatch):
    cfg = dict(core.DEFAULT_CONFIG["weibo"], cookie="SUB=web", fans_fans_uid="900", mtask_enable=True,
               mtask_cookie="SUB=mobile", like_enable=False)
    signer = core.WeiboSenior(cfg, lambda *args: None)
    calls = []
    monkeypatch.setattr(core, "current_weibo_user", lambda cookie: ("900", "offline"))
    monkeypatch.setattr(core, "daily_done", lambda key: True)
    monkeypatch.setattr(core, "mark_daily", lambda key: pytest.fail("must not mark the whole task center"))
    monkeypatch.setattr(signer, "_do_user_task", lambda result: calls.append("mtask") or False)
    signer.run()
    assert calls == ["mtask"]


def test_one_key_summary_counts_visible_tasks_and_keeps_rotated_evidence(monkeypatch):
    report = {
        "items": [
            {"id": "1", "name": "current", "state": "pending", "reason": "needs native app", "visible": True},
            {"id": "2", "name": "rotated", "state": "pending", "reason": "unconfirmed", "visible": False},
            {"id": "3", "name": "claimed this run", "state": "claimed", "reason": "verified", "visible": False},
        ],
        "verified_claims": ["3"], "signin": {"state": "confirmed"}, "errors": [],
    }

    class Client:
        def __init__(self, *args): pass
        def run(self, *, execute):
            assert execute
            return report

    monkeypatch.setattr(tc, "TaskCenter", Client)
    logs = []
    result = {"items": [], "ok": 0, "already": 0, "fail": 0}
    core.WeiboSenior({}, lambda level, message: logs.append(message))._do_user_task(result)
    assert [x["name"] for x in result["items"]] == ["任务中心 · current", "任务中心 · claimed this run"]
    assert "当前可见待办 1 项" in logs[-1]
    assert result["ok"] == 1
    assert len(result["mtask"]["items"]) == 3


@pytest.mark.parametrize("host", [
    "render-web.shuqireader.com", "m.ctrip.com", "h5.m.goofish.com",
    "spread.wtzw.com", "m.lrts.me",
])
def test_partner_landing_hosts_are_allowed_exactly(host):
    assert tc.external_allowed("https://" + host + "/official-landing")
    assert not tc.external_allowed("https://" + host + ".evil.invalid/")
    assert not tc.external_allowed("https://extra." + host + "/")
    assert not tc.external_allowed("http://" + host + "/")


def test_external_scan_waits_for_consecutive_idle_reads_after_each_discovery(tmp_path):
    server = Server()
    reads = 0

    def transport(url, **kwargs):
        nonlocal reads
        if urlparse(url).path.endswith("getTask"):
            reads += 1
            tid = str(min((reads - 1) // 2, 3) + 1)
            server.rows = [task(tid, ename="exchange_jd", noAppUrl="https://pro.m.jd.com/" + tid)]
        return server(url, **kwargs)

    visits = []
    client = tc.TaskCenter({"mtask_cookie": "SUB=private-cookie"}, transport=transport,
                           pending_path=tmp_path / "pending.json",
                           external_transport=lambda url: visits.append(url) or (200, {}, "<html></html>"))
    client.connect()
    with client._lock():
        client.refresh()
        client.run_external_tasks()
    assert visits == ["https://pro.m.jd.com/" + str(i) for i in range(1, 5)]
    assert len(client.report["actions"]) == 4
    assert all(not x["task_progress_confirmed"] for x in client.report["actions"])


@pytest.mark.parametrize("wrapper", ["baidumap://map/cost_share", "qqmap://map/h5detail"])
@pytest.mark.parametrize("target,allowed", [("https://map.baidu.com/official-activity", True),
                                             ("https://private.invalid/", False)])
def test_native_map_wrapper_only_opens_its_provided_allowed_https_page(tmp_path, wrapper, target, allowed):
    server = Server([task(ename="exchange_maps", scheme=wrapper + "?" + tc.urlencode({"url": target}))])
    visits = []
    client = runner(tmp_path, server)
    client.external_transport = lambda url: visits.append(url) or (200, {}, "<html></html>")
    report = client.run(execute=True)
    assert visits == ([target] if allowed else [])
    assert report["verified_claims"] == []
    assert not any(call["method"] == "POST" for call in server.calls)


def test_cli_only_handles_task_center_and_reports_missing_login(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(core, "load_config", lambda: {"weibo": {}})
    output = tmp_path / "report.json"
    assert tc.main(["--run", "--output", str(output)]) == 2
    assert "每日任务 Cookie" in output.read_text("utf-8")
    assert "private-web" not in capsys.readouterr().out


def test_cli_attempts_saved_desktop_cookie_without_overwriting_settings(tmp_path, monkeypatch, capsys):
    cfg = {"weibo": {"cookie": "SUB=private-desktop", "mtask_cookie": "", "mtask_follow_enable": False}}
    original = deepcopy(cfg)
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    calls = []

    def guest(url, **kwargs):
        calls.append(urlparse(url).path)
        return 200, {}, '{"ok": 1, "data": {"login": false, "st": "guest-st"}}'

    monkeypatch.setattr(tc, "http_request", guest)
    assert tc.main(["--run"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["cookie_source"] == "desktop"
    assert report["login_verified"] is False
    assert report["verified_claims"] == []
    assert calls == ["/api/config"]
    assert cfg == original


def test_pageinfo_hot_search_skips_root_scheme_and_reads_search_results(tmp_path):
    server = Server([task(ename="hot_search", scheme="sinaweibo://pageinfo?containerid=hot&extparam=opaque%2Btask")])
    original = server.__call__
    def transport(url, **kwargs):
        status, headers, body = original(url, **kwargs)
        if urlparse(url).path == "/api/container/getIndex":
            payload = json.loads(body)
            if parse_qs(urlparse(url).query)["containerid"] == ["hot"]:
                payload["data"]["scheme"] = "sinaweibo://pageinfo?containerid=hot&v_p=1"
                payload["data"]["cards"] = [{"scheme": "https://m.weibo.cn/search?containerid=actual-result"}]
            else:
                server.rows[0].update(status=2, num_done=1)
            body = json.dumps(payload)
        return status, headers, body
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = runner(tmp_path, transport, mtask_hot_search_enable=True).run(execute=True)
    assert report["verified_claims"] == ["1"]
    search = next(c for c in server.calls if c["path"] == "/search")
    assert search["query"]["extparam"] == ["opaque+task"]
    assert any(c["query"].get("containerid") == ["actual-result"] for c in server.calls)


def test_recommended_like_skips_existing_and_self_and_claims_after_readback(tmp_path):
    server = Server([task(ename="act_like_hot", scheme="sinaweibo://changegroup?groupid=like-feed")])
    server.on_like = lambda mid: server.rows[0].update(num_done=1, status=2)
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = runner(tmp_path, server).run(execute=True)
    writes = [c for c in server.calls if c["path"] == "/api/attitudes/create"]
    assert [c["data"]["id"] for c in writes] == ["403"]
    assert report["actions"] == [{"id": "1", "action": "like",
                                   "action_confirmed": True, "task_progress_confirmed": True}]
    assert report["verified_claims"] == ["1"]


def test_successful_like_without_task_progress_is_not_repeated(tmp_path):
    server = Server([task(ename="act_like_hot", scheme="sinaweibo://changegroup?groupid=like-feed")])
    first = runner(tmp_path, server).run(execute=True)
    second = runner(tmp_path, server).run(execute=True)
    assert sum(c["path"] == "/api/attitudes/create" for c in server.calls) == 1
    assert first["actions"][0]["action_confirmed"] is True
    assert first["actions"][0]["task_progress_confirmed"] is False
    assert second["actions"] == []
    assert second["counts"]["pending"] == 1


def test_disabled_task_like_never_loads_recommended_posts(tmp_path):
    server = Server([task(ename="act_like_hot", scheme="sinaweibo://changegroup?groupid=like-feed")])
    report = runner(tmp_path, server, mtask_like_enable=False).run(execute=True)
    assert not any(c["path"].startswith("/api/attitudes") for c in server.calls)
    assert "已关闭" in report["items"][0]["reason"]


def test_external_visits_use_separate_transport_and_require_progress(tmp_path):
    server = Server([task(ename="exchange_jd", noAppUrl="https://pro.m.jd.com/test?token=partner-issued")])
    calls = []
    def partner(url):
        calls.append(url)
        return 200, {}, "real landing"
    client = tc.TaskCenter({"mtask_cookie": "SUB=private-cookie"}, transport=server,
                           external_transport=partner, pending_path=tmp_path / "pending.json")
    first = client.run(execute=True)
    tc.TaskCenter(client.cfg, transport=server, external_transport=partner,
                  pending_path=client.pending_path).run(execute=True)
    assert len(calls) == 1 and "private-cookie" not in calls[0]
    assert first["counts"]["pending"] == 1
    assert first["actions"][0]["action_confirmed"] is True
    assert first["actions"][0]["task_progress_confirmed"] is False


def test_real_external_progress_is_claimed_and_assets_rechecked(tmp_path):
    server = Server([task(ename="exchange_jd", noAppUrl="https://pro.m.jd.com/test")])
    server.assets = {"points": {"value": 100}, "money": {"value": "1.20"}}
    def partner(url):
        server.rows[0].update(status=2, num_done=1)
        return 200, {}, "real visit"
    def claim(tid):
        server.rows[0].update(status=3)
        server.assets["points"]["value"] = 105
        server.assets["money"]["value"] = "1.23"
    server.on_claim = claim
    report = tc.TaskCenter({"mtask_cookie": "SUB=private-cookie"}, transport=server,
                           external_transport=partner, pending_path=tmp_path / "pending.json").run(execute=True)
    assert report["verified_claims"] == ["1"]
    assert report["asset_changes"] == {"points": "5", "money": "0.03"}


@pytest.mark.parametrize("url", [
    "http://m.jd.com/task", "https://jd.com.evil.invalid/task",
    "https://127.0.0.1/task", "https://m.jd.com:444/task",
    "https://user:secret@m.jd.com/task", "sinaweibo://browser?url=https://m.jd.com/",
])
def test_external_host_filter_rejects_unapproved_targets(url):
    assert not tc.external_allowed(url)


def test_external_redirect_never_forwards_account_headers():
    req = tc.urllib.request.Request("https://pro.m.jd.com/task",
                                   headers={"Cookie": "SUB=private", "Authorization": "private"})
    redirected = tc._ExternalRedirects().redirect_request(
        req, None, 302, "Found", {}, "https://m.jd.com/landing")
    assert redirected.get_header("Cookie") is None
    assert redirected.get_header("Authorization") is None
    with pytest.raises(tc.TaskCenterError):
        tc._ExternalRedirects().redirect_request(req, None, 302, "Found", {}, "sinaweibo://browser")


def test_missing_rotating_offer_does_not_hide_it_or_block_other_claims(tmp_path):
    server = Server([task("1", ename="exchange_jd", noAppUrl="https://pro.m.jd.com/test"),
                     task("2", status=2, done=1)])
    def partner(url):
        server.rows = [r for r in server.rows if r["id"] != "1"]
        return 200, {}, "real landing"
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = tc.TaskCenter({"mtask_cookie": "SUB=private-cookie"}, transport=server,
                           external_transport=partner, pending_path=tmp_path / "pending.json").run(execute=True)
    assert report["verified_claims"] == ["2"]
    missing = next(r for r in report["items"] if r["id"] == "1")
    assert missing["state"] == "pending" and not missing["visible"]
    assert "待确认" in missing["reason"]
    assert "进度未变化" not in missing["reason"]
    assert not report["readback_ok"]


def test_missing_task_after_confirmed_like_remains_unknown_in_report(tmp_path):
    server = Server([task(ename="act_like_hot", scheme="sinaweibo://changegroup?groupid=like-feed")])
    server.on_like = lambda mid: server.rows.clear()
    report = runner(tmp_path, server).run(execute=True)
    assert report["actions"][0]["action_confirmed"] is True
    assert report["actions"][0]["task_progress_confirmed"] is False
    assert "待确认" in report["items"][0]["reason"]
    assert "但未计入" not in report["items"][0]["reason"]


def test_click_completion_requires_real_server_flag_and_token(tmp_path):
    server = Server([task("1", ename="promo", click_completion=1, token="server-issued"),
                     task("2", ename="promo", click_completion=1)])
    server.on_complete = lambda data: server.rows[0].update(status=2, num_done=1)
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = runner(tmp_path, server).run(execute=True)
    writes = [c for c in server.calls if c["path"].endswith("/task/complete")]
    assert len(writes) == 1 and writes[0]["data"]["token"] == "server-issued"
    assert report["verified_claims"] == ["1"]
    assert "server-issued" not in json.dumps(report)


def test_one_key_repost_and_comment_run_before_task_center(monkeypatch):
    cfg = dict(core.DEFAULT_CONFIG["weibo"], cookie="SUB=offline", fans_fans_uid="900",
               mtask_enable=True, repost_enable=True, comment_enable=True, like_enable=False)
    signer = core.WeiboSenior(cfg, lambda *args: None)
    calls = []
    monkeypatch.setattr(core, "current_weibo_user", lambda cookie: ("900", "offline"))
    monkeypatch.setattr(core, "daily_done", lambda key: False)
    monkeypatch.setattr(signer, "_sign_topics", lambda *args: False)
    monkeypatch.setattr(signer, "_do_repost", lambda *args: calls.append("repost") or False)
    monkeypatch.setattr(signer, "_do_comment", lambda *args: calls.append("comment") or False)
    monkeypatch.setattr(signer, "_do_user_task", lambda *args: calls.append("mtask") or False)
    signer.run()
    assert calls == ["repost", "comment", "mtask"]


def test_rotating_external_list_discovers_new_visible_tasks_without_stale_links(tmp_path):
    first = task("1", ename="exchange_jd", noAppUrl="https://pro.m.jd.com/first")
    second = task("2", ename="exchange_baidu", noAppUrl="https://activity.baidu.com/second")
    server = Server([first])
    calls = []
    def partner(url):
        calls.append(url)
        if url.endswith("first"):
            server.rows = [deepcopy(second)]
        return 200, {}, "real landing"
    client = tc.TaskCenter({"mtask_cookie": "SUB=private-cookie"}, transport=server,
                           external_transport=partner, pending_path=tmp_path / "pending.json")
    report = client.run(execute=True)
    assert calls == [first["noAppUrl"], second["noAppUrl"]]
    assert report["observed_count"] == 2
    assert report["visible_counts"]["pending"] == 1
    assert not report["complete"]


def test_like_list_rejection_does_not_block_unrelated_ready_reward(tmp_path):
    server = Server([task("1", ename="act_like_hot", scheme="sinaweibo://changegroup?groupid=like-feed"),
                     task("2", status=2, done=1)])
    server.on_claim = lambda tid: server.rows[1].update(status=3)
    def transport(url, **kwargs):
        if urlparse(url).path == "/api/container/getIndex":
            return 200, {}, '{"ok":0,"msg":"recommendations unavailable"}'
        return server(url, **kwargs)
    report = runner(tmp_path, transport).run(execute=True)
    assert report["verified_claims"] == ["2"]
    assert report["counts"]["pending"] == 1


@pytest.mark.parametrize("mime", ["audio/mpeg", "video/mp4", "application/octet-stream"])
def test_external_fetch_refuses_media_before_reading_response_body(mime):
    class Response:
        code = 200
        headers = {"Content-Type": mime}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, *args): pytest.fail("External landing visits must not download media or executables")
    class Opener:
        def open(self, req, timeout): return Response()
    with pytest.raises(tc.TaskCenterError, match="未下载"):
        OFFLINE_HTTP_REQUEST("https://m.jd.com/test", opener=Opener(), html_only=True)


def test_task_csrf_refresh_is_used_for_later_queries_and_claims(tmp_path):
    server = Server([task(status=2, done=1)])
    def transport(url, **kwargs):
        status, headers, body = server(url, **kwargs)
        if urlparse(url).path == "/c/checkin/getTask":
            payload = json.loads(body)
            payload["st"] = "rotated-task-session"
            body = json.dumps(payload)
        return status, headers, body
    server.on_claim = lambda tid: server.rows[0].update(status=3)
    report = runner(tmp_path, transport).run(execute=True)
    claim = next(c for c in server.calls if c["path"].endswith("/claim"))
    assert claim["query"]["st"] == ["rotated-task-session"]
    assert "rotated-task-session" not in json.dumps(report)


def test_cli_keeps_confirmed_results_when_later_operation_fails(tmp_path, monkeypatch, capsys):
    class LaterFailure(tc.TaskCenter):
        def run(self, *, execute=False):
            self.report.update(mode="run", login_verified=True, verified_claims=["confirmed-earlier"])
            raise OSError("later state write failed")
    monkeypatch.setattr(core, "load_config", lambda: {"weibo": {"mtask_cookie": "SUB=private-cookie"}})
    monkeypatch.setattr(tc, "TaskCenter", LaterFailure)
    assert tc.main(["--run"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["verified_claims"] == ["confirmed-earlier"]
    assert report["login_verified"] is True
    assert "private-cookie" not in json.dumps(report)
