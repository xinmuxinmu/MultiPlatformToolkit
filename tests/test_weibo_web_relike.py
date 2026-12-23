"""Verify web re-like ordering and recovery without external account actions."""
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.signin import core


MID = "5378911664866958"
COOKIE = "SUB=offline-account; XSRF-TOKEN=offline%2Bcsrf"


@pytest.fixture(autouse=True)
def isolate_external_io(monkeypatch):
    def unexpected_request(*args, **kwargs):
        raise AssertionError("tests must not send real HTTP requests")

    monkeypatch.setattr(core, "request", unexpected_request)
    monkeypatch.setattr(core.time, "sleep", lambda seconds: None)


def _actions():
    return core.WeiboActions(COOKIE, Mock())


def _record_steps(monkeypatch, actions, states, *, write_error=None):
    steps = []
    states = iter(states)

    def read(mid):
        assert mid == MID
        state = next(states)
        steps.append(("read", state))
        if isinstance(state, Exception):
            raise state
        return state

    def write(mid, liked):
        assert mid == MID
        steps.append(("write", liked))
        if write_error is not None:
            write_error(liked)

    monkeypatch.setattr(actions, "is_liked", read)
    monkeypatch.setattr(actions, "_set_web_like_state", write)
    return steps


@pytest.mark.parametrize(("states", "expected"), [
    ([True, False, True], [("read", True), ("write", False),
                           ("read", False), ("write", True), ("read", True)]),
    ([False, True], [("read", False), ("write", True), ("read", True)]),
    ([True, True, None, False, False, None, True],
     [("read", True), ("write", False), ("read", True), ("read", None),
      ("read", False), ("write", True), ("read", False),
      ("read", None), ("read", True)]),
])
def test_relike_waits_for_each_confirmed_transition(monkeypatch, states, expected):
    actions = _actions()
    steps = _record_steps(monkeypatch, actions, states)
    assert actions.refresh_web_like(MID) is True
    assert steps == expected


def test_unknown_initial_state_never_submits_an_action(monkeypatch):
    actions = _actions()
    steps = _record_steps(monkeypatch, actions, [None])
    with pytest.raises(core.SignError, match="点赞前状态"):
        actions.refresh_web_like(MID)
    assert steps == [("read", None)]


def test_missing_csrf_stops_before_reading_or_writing(monkeypatch):
    actions = core.WeiboActions("SUB=offline-account", Mock())
    read = Mock()
    write = Mock()
    monkeypatch.setattr(actions, "is_liked", read)
    monkeypatch.setattr(actions, "_set_web_like_state", write)
    with pytest.raises(core.SignError, match="XSRF-TOKEN"):
        actions.refresh_web_like(MID)
    read.assert_not_called()
    write.assert_not_called()


def test_unconfirmed_cancel_restores_like_and_reports_failure(monkeypatch):
    actions = _actions()
    steps = _record_steps(monkeypatch, actions, [True, True, None, True, True])
    with pytest.raises(core.SignError, match="已恢复原有点赞.*仍记为失败"):
        actions.refresh_web_like(MID)
    assert steps == [("read", True), ("write", False), ("read", True),
                     ("read", None), ("read", True), ("write", True),
                     ("read", True)]


def test_cancel_timeout_also_restores_original_like(monkeypatch):
    actions = _actions()

    def reject_cancel(liked):
        if not liked:
            raise core.SignError("取消请求超时")

    steps = _record_steps(monkeypatch, actions, [True, True], write_error=reject_cancel)
    with pytest.raises(core.SignError, match="取消请求超时.*已恢复原有点赞"):
        actions.refresh_web_like(MID)
    assert steps == [("read", True), ("write", False),
                     ("write", True), ("read", True)]


def test_read_error_after_cancel_restores_like_and_preserves_error(monkeypatch):
    actions = _actions()
    error = core.SignError("查询暂时失败")
    steps = _record_steps(monkeypatch, actions, [True, error, True])
    with pytest.raises(core.SignError, match="查询暂时失败.*已恢复原有点赞"):
        actions.refresh_web_like(MID)
    assert steps == [("read", True), ("write", False), ("read", error),
                     ("write", True), ("read", True)]


def test_failed_relike_gets_one_restoration_attempt(monkeypatch):
    actions = _actions()
    attempts = []

    def fail_first_relike(liked):
        attempts.append(liked)
        if attempts == [False, True]:
            raise core.SignError("重新点赞请求失败")

    steps = _record_steps(monkeypatch, actions, [True, False, True],
                          write_error=fail_first_relike)
    with pytest.raises(core.SignError, match="重新点赞请求失败.*已恢复原有点赞"):
        actions.refresh_web_like(MID)
    assert steps == [("read", True), ("write", False), ("read", False),
                     ("write", True), ("write", True), ("read", True)]


def test_failed_restoration_reports_that_original_like_is_unconfirmed(monkeypatch):
    actions = _actions()

    def reject_all_writes(liked):
        raise core.SignError("设置失败")

    steps = _record_steps(monkeypatch, actions, [True], write_error=reject_all_writes)
    with pytest.raises(core.SignError, match="恢复原有点赞也未确认成功"):
        actions.refresh_web_like(MID)
    assert steps == [("read", True), ("write", False), ("write", True)]


def test_unliked_post_failure_does_not_run_original_like_restoration(monkeypatch):
    actions = _actions()

    def reject_write(liked):
        raise core.SignError("请求被拒绝")

    steps = _record_steps(monkeypatch, actions, [False], write_error=reject_write)
    with pytest.raises(core.SignError, match="请求被拒绝"):
        actions.refresh_web_like(MID)
    assert steps == [("read", False), ("write", True)]


@pytest.mark.parametrize(("liked", "path"), [(False, "cancelLike"), (True, "setLike")])
def test_web_action_uses_explicit_json_request_and_decoded_csrf(monkeypatch, liked, path):
    request = Mock(return_value=(200, {}, '{"ok":1}'))
    monkeypatch.setattr(core, "request", request)
    _actions()._set_web_like_state(MID, liked)
    args, kwargs = request.call_args
    assert args == ("https://weibo.com/ajax/statuses/" + path,)
    assert kwargs["method"] == "POST"
    assert json.loads(kwargs["data"]) == {"id": MID}
    assert kwargs["headers"]["Cookie"] == COOKIE
    assert kwargs["headers"]["X-XSRF-TOKEN"] == "offline+csrf"
    assert kwargs["headers"]["Content-Type"] == "application/json"


@pytest.mark.parametrize(("status", "body"), [
    (500, '{"ok":1}'),
    (200, '{"ok":0,"msg":"拒绝访问"}'),
    (200, '{"ok":-100}'),
    (200, '{}'),
    (200, '[]'),
    (200, '<html>login</html>'),
])
def test_web_action_never_accepts_http_or_business_failure(monkeypatch, status, body):
    monkeypatch.setattr(core, "request", Mock(return_value=(status, {}, body)))
    with pytest.raises(core.SignError):
        _actions()._set_web_like_state(MID, True)


def test_web_action_does_not_expose_cookie_or_redirect_in_rejection(monkeypatch):
    body = json.dumps({"ok": 0, "msg":
                       "offline-account https://weibo.com/login?token=private-marker"})
    monkeypatch.setattr(core, "request", Mock(return_value=(200, {}, body)))
    with pytest.raises(core.SignError) as error:
        _actions()._set_web_like_state(MID, False)
    assert "offline-account" not in str(error.value)
    assert "private-marker" not in str(error.value)
