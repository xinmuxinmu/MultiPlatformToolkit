"""Verify interaction results using fake clients and task-page snapshots only."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.signin import core


MID = "5378911664866958"
SECOND_MID = "5378911664866959"
BLOGGER_UID = "1000000001"
SELF_UID = "2000000002"
COOKIE = "SUB=unit-test"


@pytest.fixture(autouse=True)
def isolate_external_io(monkeypatch):
    def unexpected_request(*args, **kwargs):
        raise AssertionError("tests must not send real HTTP requests")

    monkeypatch.setattr(core, "request", unexpected_request)
    monkeypatch.setattr(core, "current_weibo_user", lambda cookie: (SELF_UID, "测试账号"))
    monkeypatch.setattr(core, "load_config", lambda: {"weibo": {}})
    monkeypatch.setattr(core, "save_config", Mock())
    monkeypatch.setattr(core, "load_liked", lambda: {})
    monkeypatch.setattr(core, "save_liked", Mock())
    monkeypatch.setattr(core, "daily_done", lambda key: False)
    monkeypatch.setattr(core, "mark_daily", Mock())
    monkeypatch.setattr(core.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(core, "sleep_between", lambda *args: None)


def _result():
    return {"total": 0, "ok": 0, "already": 0, "fail": 0, "items": []}


def _signer(**overrides):
    config = {"cookie": COOKIE, "like_enable": True, "fans_enable": True,
              "fans_blogger_uid": BLOGGER_UID, "fans_fans_uid": SELF_UID,
              "like_chaohua": "另一个博主"}
    config.update(overrides)
    return core.WeiboSenior(config, lambda *args: None)


def _task_page(*, complete=False, status=1, text="待打卡", date=None, disabled=False):
    return ("https://page.star.weibo.com/z/bigFans", "test-page", {
        "today": {"addtime": date if date is not None else core.time.strftime("%Y%m%d"),
                  "status": status, "text": text},
        "inter_list": [{"title": "博文互动", "disabled": disabled,
                        "action_text": "已完成" if complete else "去互动"}],
    })


class _FakeActions:
    def __init__(self, posts=None, readback_states=None):
        self.posts = posts if posts is not None else [{
            "mid": MID, "mblogid": "PostUnit1", "author": "目标博主",
            "text": "测试原创微博", "liked": False}]
        self.fetched_uids = []
        self.likes = []
        self.app_refreshes = []
        self.readbacks = []
        self.readback_states = readback_states if readback_states is not None else {}

    def fetch_user_posts(self, uid, **kwargs):
        self.fetched_uids.append(str(uid))
        return deepcopy(self.posts)

    def like(self, mid):
        self.likes.append(str(mid))
        return True

    def refresh_app_like(self, mid):
        self.app_refreshes.append(str(mid))
        self.likes.append(str(mid))
        return True

    def is_liked(self, mid):
        self.readbacks.append(str(mid))
        return self.readback_states.get(str(mid), False)

    def resolve_uid(self, name):
        raise AssertionError("fans interaction must use its configured blogger UID")

    def fetch_chaohua_posts(self, *args, **kwargs):
        raise AssertionError("other authors cannot satisfy the blogger interaction")


def _two_feed_candidates():
    first = _FakeActions().posts[0]
    return [first, {**first, "mid": SECOND_MID, "mblogid": "PostUnit2"}]


@pytest.mark.parametrize("verified", [True, False, None])
def test_like_requires_readback_after_app_acknowledgement(monkeypatch, verified):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    calls = []
    app = Mock()
    app.like.side_effect = lambda mid: calls.append(("app-like", mid)) or {"id": mid}
    monkeypatch.setattr(actions, "_app_client", lambda: app)
    monkeypatch.setattr(actions, "is_liked",
                        lambda mid: calls.append(("show", mid)) or verified, raising=False)
    try:
        outcome = actions.like(MID)
    except core.SignError:
        outcome = False
    assert calls[0] == ("app-like", MID)
    assert len(calls) >= 2
    assert all(call == ("show", MID) for call in calls[1:])
    app.like.assert_called_once_with(MID)
    if verified is True:
        assert outcome is True
    else:
        assert not outcome, "an acknowledgement cannot substitute for confirmed liked state"


@pytest.mark.parametrize(("payload", "expected"), [
    ({"id": MID, "attitudes_status": 1}, True),
    ({"id": MID, "attitudes_status": "1"}, True),
    ({"id": MID, "attitudes_status": 0}, False),
    ({"id": MID, "attitudes_status": "0"}, False),
    ({"id": MID, "attitudes_status": True}, True),
    ({"id": MID, "attitudes_status": False}, False),
    ({"id": MID, "attitudes_status": None}, None),
    ({"id": MID, "attitudes_status": 2}, None),
    ({"id": MID, "attitudes_status": "2"}, None),
    ({"idstr": MID, "attitudes_status": 1}, True),
    ({"id": MID}, None),
    ({"id": "unrelated-post", "attitudes_status": 1}, None),
    ({"attitudes_status": 1}, None),
])
def test_is_liked_reads_the_ordinary_web_show_state(monkeypatch, payload, expected):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    calls = []
    monkeypatch.setattr(actions, "_get", lambda url, **kwargs: calls.append(url) or payload)
    assert actions.is_liked(MID) is expected
    assert len(calls) == 1
    url = urlsplit(calls[0])
    assert url.netloc == "weibo.com"
    assert url.path == "/ajax/statuses/show"
    assert parse_qs(url.query)["id"] == [MID]


def test_delayed_web_like_confirmation_does_not_send_another_like(monkeypatch):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    app = Mock()
    monkeypatch.setattr(actions, "_app_client", lambda: app)
    states = Mock(side_effect=[False, True])
    monkeypatch.setattr(actions, "is_liked", states)
    assert actions.like(MID) is True
    app.like.assert_called_once_with(MID)
    assert states.call_count == 2


@pytest.mark.parametrize(("complete", "status", "text", "expected"), [
    (True, 1, "待打卡", True),
    (False, 3, "已领", True),
    (False, 6, "已补签", True),
    (False, 1, "已领", True),
    (False, 1, "待打卡", False),
    (False, 2, "打卡", False),
])
def test_fans_blog_completion_requires_todays_explicit_progress(
        monkeypatch, complete, status, text, expected):
    signer = _signer()
    page = _task_page(complete=complete, status=status, text=text, disabled=True)
    monkeypatch.setattr(signer, "_fans_page", lambda *args: deepcopy(page))
    assert signer._fans_blog_complete(COOKIE, attempts=1) is expected


def test_old_task_date_cannot_confirm_todays_blog_interaction(monkeypatch):
    signer = _signer()
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")
    monkeypatch.setattr(signer, "_fans_page",
                        lambda *args: _task_page(complete=True, status=3, text="已领", date=yesterday))
    try:
        outcome = signer._fans_blog_complete(COOKIE, attempts=1)
    except core.SignError:
        outcome = False
    assert not outcome


def test_fans_readback_retries_until_progress_is_confirmed(monkeypatch):
    signer = _signer()
    pages = [_task_page(), _task_page(), _task_page(complete=True)]
    fetch = Mock(side_effect=pages)
    monkeypatch.setattr(signer, "_fans_page", fetch)
    assert signer._fans_blog_complete(COOKIE, attempts=4) is True
    assert fetch.call_count == 3


def test_confirmed_fans_progress_skips_another_like(monkeypatch):
    signer = _signer()
    checks = Mock(return_value=True)
    monkeypatch.setattr(signer, "_fans_blog_complete", checks)
    actions = Mock(side_effect=AssertionError("no new like after completion"))
    monkeypatch.setattr(core, "WeiboActions", actions)
    result = _result()
    assert signer._do_blogger_like(COOKIE, result) is True
    checks.assert_called_once()
    assert checks.call_args.args[0] == COOKIE
    assert checks.call_args.kwargs.get("attempts", 1) == 1
    assert result["already"] == 1
    assert result["ok"] == 0
    actions.assert_not_called()


@pytest.mark.parametrize("eventual_completion", [True, False])
def test_fans_like_uses_target_uid_and_server_state_over_old_history(
        monkeypatch, eventual_completion):
    signer = _signer()
    actions = _FakeActions()
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    monkeypatch.setattr(core, "load_liked", lambda: {"PostUnit1": 123})
    checks = Mock(side_effect=[False, eventual_completion])
    monkeypatch.setattr(signer, "_fans_blog_complete", checks)
    result = _result()
    assert signer._do_blogger_like(COOKIE, result) is eventual_completion
    assert actions.fetched_uids == [BLOGGER_UID]
    assert actions.app_refreshes == [MID]
    assert actions.likes == [MID], "an incomplete daily task uses the App refresh path"
    assert checks.call_count == 2
    assert checks.call_args_list[0].kwargs.get("attempts", 1) == 1
    assert checks.call_args_list[1].kwargs["attempts"] == 4
    assert result["ok"] == int(eventual_completion)
    assert result["fail"] == int(not eventual_completion)


def test_ordinary_like_skips_stale_feed_entry_when_show_already_liked(monkeypatch):
    signer = _signer(fans_enable=False, like_chaohua=BLOGGER_UID)
    actions = _FakeActions(_two_feed_candidates(), {MID: True, SECOND_MID: False})
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    monkeypatch.setattr(core, "load_liked", lambda: {"PostUnit1": 123})
    result = _result()
    assert signer._do_blogger_like(COOKIE, result) is True
    assert actions.readbacks == [MID, SECOND_MID]
    assert actions.likes == [SECOND_MID]
    assert result["ok"] == 1
    assert result["fail"] == 0
    core.save_liked.assert_called_once()
    saved = core.save_liked.call_args.args[0]
    assert saved["PostUnit1"] == 123
    assert "PostUnit2" in saved


def test_ordinary_selection_returns_no_candidate_when_all_show_states_are_liked(monkeypatch):
    signer = _signer(fans_enable=False, like_chaohua=BLOGGER_UID)
    actions = _FakeActions(_two_feed_candidates(), {MID: True, SECOND_MID: True})
    assert signer._select_unliked_post(actions, actions.posts) is None
    assert actions.readbacks == [MID, SECOND_MID]
    assert actions.likes == []
    core.save_liked.assert_not_called()
    core.mark_daily.assert_not_called()


def test_ordinary_like_reports_failure_when_all_show_states_are_unknown(monkeypatch):
    signer = _signer(fans_enable=False, like_chaohua=BLOGGER_UID)
    actions = _FakeActions(_two_feed_candidates(), {MID: None, SECOND_MID: None})
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    monkeypatch.setattr(signer, "_sign_topics", lambda *args: False)
    result = signer.run()
    assert actions.readbacks == [MID, SECOND_MID]
    assert actions.likes == []
    assert result["fail"] == 1
    assert result["ok"] == result["already"] == 0
    assert any(item["name"] == "博主点赞" and item["state"] == "fail"
               for item in result["items"])
    core.save_liked.assert_not_called()
    core.mark_daily.assert_not_called()


def test_ordinary_candidate_show_error_aborts_before_like_or_history_write(monkeypatch):
    signer = _signer(fans_enable=False, like_chaohua=BLOGGER_UID)
    actions = _FakeActions(_two_feed_candidates())
    readback = Mock(side_effect=core.SignError("离线前置回读被拒绝"))
    monkeypatch.setattr(actions, "is_liked", readback)
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    with pytest.raises(core.SignError, match="离线前置回读被拒绝"):
        signer._do_blogger_like(COOKIE, _result())
    readback.assert_called_once_with(MID)
    assert actions.likes == []
    core.save_liked.assert_not_called()
    core.mark_daily.assert_not_called()


@pytest.mark.parametrize("feed_liked", [True, None], ids=["feed-liked", "feed-unknown"])
@pytest.mark.parametrize("detail_liked", [True, None], ids=["detail-liked", "detail-unknown"])
@pytest.mark.parametrize("task_complete", [True, False], ids=["task-complete", "task-pending"])
def test_pending_fans_interaction_allows_one_attempt_despite_prior_like_history(
        monkeypatch, feed_liked, detail_liked, task_complete):
    signer = _signer()
    posts = _two_feed_candidates()
    posts[0]["liked"] = feed_liked
    actions = _FakeActions(posts, {MID: detail_liked, SECOND_MID: False})
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    monkeypatch.setattr(core, "load_liked", lambda: {"PostUnit1": 123})
    monkeypatch.setattr(core, "daily_done", lambda key: key == "like")
    monkeypatch.setattr(signer, "_sign_topics", lambda *args: False)
    monkeypatch.setattr(signer, "_do_fans_task", lambda *args: False)
    checks = Mock(side_effect=[False, task_complete])
    monkeypatch.setattr(signer, "_fans_blog_complete", checks)
    result = signer.run()
    assert actions.fetched_uids == [BLOGGER_UID]
    assert actions.likes == [MID], "an incomplete daily fans task permits one attempt on an old liked post"
    assert actions.app_refreshes == [MID]
    assert actions.readbacks == [], "ordinary preflight must not block a fans-task attempt"
    assert checks.call_count == 2
    assert checks.call_args_list[-1].kwargs["attempts"] == 4
    assert result["ok"] == int(task_complete)
    assert result["fail"] == int(not task_complete)
    assert result["already"] == 0
    if task_complete:
        core.mark_daily.assert_called_once_with("like")
    else:
        core.mark_daily.assert_not_called()
        assert any(item["name"] == "博主点赞" and item["state"] == "fail"
                   for item in result["items"])


def test_old_daily_like_cache_does_not_skip_incomplete_fans_interaction(monkeypatch):
    signer = _signer()
    actions = _FakeActions()
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    monkeypatch.setattr(core, "daily_done", lambda key: key == "like")
    monkeypatch.setattr(signer, "_sign_topics", lambda *args: False)
    monkeypatch.setattr(signer, "_do_fans_task", lambda *args: False)
    checks = Mock(return_value=False)
    monkeypatch.setattr(signer, "_fans_blog_complete", checks)
    result = signer.run()
    assert actions.likes == [MID]
    assert result["ok"] == 0
    assert result["already"] == 0
    assert result["fail"] == 1
    assert checks.call_args_list[-1].kwargs["attempts"] == 4
    assert "like" not in [call.args[0] for call in core.mark_daily.call_args_list]


def test_ordinary_like_keeps_the_daily_completion_shortcut(monkeypatch):
    signer = _signer(fans_enable=False)
    monkeypatch.setattr(core, "daily_done", lambda key: key == "like")
    monkeypatch.setattr(signer, "_sign_topics", lambda *args: False)
    like = Mock(side_effect=AssertionError("ordinary daily-complete likes must be skipped"))
    monkeypatch.setattr(signer, "_do_blogger_like", like)
    result = signer.run()
    assert result["already"] == 1
    like.assert_not_called()


def test_web_read_reports_login_required_without_exposing_redirect(monkeypatch):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    private_marker = "do-not-log-redirect-query"
    # Only the ok/url shape comes from the observed readback; this URL is synthetic.
    payload = {"ok": -100,
               "url": "https://weibo.com/login.php?return_to=" + private_marker}
    monkeypatch.setattr(core, "request",
                        Mock(return_value=(200, {}, json.dumps(payload))))
    with pytest.raises(core.SignError) as error:
        actions._get("https://weibo.com/ajax/statuses/show?id=" + MID)
    message = str(error.value)
    assert "登录" in message
    assert "-100" in message
    assert private_marker not in message


@pytest.mark.parametrize(("status", "payload", "reason"), [
    (403, {"ok": 0, "msg": "离线访问被拒绝"}, "离线访问被拒绝"),
    (500, {"error": "离线服务异常"}, "离线服务异常"),
])
def test_web_read_preserves_http_error_reason_without_dumping_body(
        monkeypatch, status, payload, reason):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    payload = {**payload, "unrelated_private_data": "do-not-dump-response-body"}
    monkeypatch.setattr(core, "request",
                        Mock(return_value=(status, {}, json.dumps(payload))))
    with pytest.raises(core.SignError) as error:
        actions._get("https://weibo.com/ajax/statuses/show?id=" + MID)
    message = str(error.value)
    assert "HTTP" in message and str(status) in message
    assert reason in message
    assert "do-not-dump-response-body" not in message


@pytest.mark.parametrize("payload", [
    {"ok": 0, "error_code": 100001, "errmsg": "离线业务拒绝"},
    {"ok": 0, "error_code": "100001", "errmsg": "离线业务拒绝"},
])
def test_web_read_preserves_business_code_and_errmsg(monkeypatch, payload):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    payload = {**payload, "unrelated_private_data": "do-not-dump-response-body"}
    monkeypatch.setattr(core, "request",
                        Mock(return_value=(200, {}, json.dumps(payload))))
    with pytest.raises(core.SignError) as error:
        actions._get("https://weibo.com/ajax/statuses/mymblog?uid=" + BLOGGER_UID)
    message = str(error.value)
    assert "100001" in message
    assert "离线业务拒绝" in message
    assert "do-not-dump-response-body" not in message


@pytest.mark.parametrize("field", ["ok", "errno", "error_code"])
def test_web_read_does_not_echo_arbitrary_strings_as_error_codes(monkeypatch, field):
    secret = "offline-cookie-marker"
    actions = core.WeiboActions("SUB=" + secret, lambda *args: None)
    payload = {"ok": 0, field: secret, "msg": "离线读取失败"}
    monkeypatch.setattr(core, "request",
                        Mock(return_value=(200, {}, json.dumps(payload))))
    with pytest.raises(core.SignError) as error:
        actions._get("https://weibo.com/ajax/statuses/show?id=" + MID)
    assert secret not in str(error.value)
    assert "离线读取失败" in str(error.value)


@pytest.mark.parametrize("payload", [
    {"ok": -100, "url": "https://weibo.com/login.php"},
    {"ok": 0, "errmsg": "离线读取失败"},
    None,
    [],
    {},
    {"ok": 1},
    {"ok": 1, "data": None},
    {"ok": 1, "data": []},
    {"ok": 1, "data": {}},
    {"ok": 1, "data": {"list": None}},
    {"ok": 1, "data": {"list": {}}},
])
def test_user_posts_error_or_missing_structure_is_not_an_empty_feed(monkeypatch, payload):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    monkeypatch.setattr(core, "request",
                        Mock(return_value=(200, {}, json.dumps(payload))))
    with pytest.raises(core.SignError):
        actions.fetch_user_posts(BLOGGER_UID, pages=1)


@pytest.mark.parametrize("payload", [
    {"ok": 1, "data": {"list": []}},
    {"data": {"list": []}},
])
def test_user_posts_accepts_an_explicitly_empty_feed(monkeypatch, payload):
    actions = core.WeiboActions(COOKIE, lambda *args: None, app_uid=SELF_UID)
    monkeypatch.setattr(core, "request",
                        Mock(return_value=(200, {}, json.dumps(payload))))
    assert actions.fetch_user_posts(BLOGGER_UID, pages=1) == []


@pytest.mark.parametrize("through_run", [False, True])
def test_fans_original_feed_failure_stops_before_actions_and_cache(monkeypatch, through_run):
    signer = _signer()
    signer.log = Mock()
    monkeypatch.setattr(signer, "_fans_blog_complete", Mock(return_value=False))
    actions = core.WeiboActions(COOKIE, signer.log, app_uid=SELF_UID)
    reason = "普通网页读取需要重新登录（-100）"
    fetch = Mock(side_effect=core.SignError(reason))
    monkeypatch.setattr(actions, "fetch_user_posts", fetch)
    like = Mock(side_effect=AssertionError("feed failure must not submit a like"))
    app_client = Mock(side_effect=AssertionError("feed failure must not open an action client"))
    topic_posts = Mock(side_effect=AssertionError("fans feed failure must not use another feed"))
    monkeypatch.setattr(actions, "like", like)
    monkeypatch.setattr(actions, "_app_client", app_client)
    monkeypatch.setattr(actions, "fetch_chaohua_posts", topic_posts)
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    if through_run:
        monkeypatch.setattr(signer, "_sign_topics", lambda *args: False)
        monkeypatch.setattr(signer, "_do_fans_task", lambda *args: False)
        result = signer.run()
        assert result["fail"] == 1
        assert result["ok"] == 0
        assert result["already"] == 0
        assert reason in result["error"]
        assert any(item["name"] == "博主点赞" and item["state"] == "fail"
                   and reason in item["msg"] for item in result["items"])
    else:
        with pytest.raises(core.SignError, match="-100"):
            signer._do_blogger_like(COOKIE, _result())
    fetch.assert_called_once_with(BLOGGER_UID, pages=2)
    like.assert_not_called()
    app_client.assert_not_called()
    topic_posts.assert_not_called()
    core.save_liked.assert_not_called()
    core.mark_daily.assert_not_called()
    messages = "\n".join(str(call.args[-1]) for call in signer.log.call_args_list)
    assert "超话" not in messages
    assert "没有可点赞" not in messages
    assert "没有找到未点赞" not in messages
