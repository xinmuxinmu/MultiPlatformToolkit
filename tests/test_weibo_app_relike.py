"""Confirm fans re-likes use the existing App action after web cancellation."""
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.signin import core


MID = "5378911664866958"
COOKIE = "SUB=offline-account; XSRF-TOKEN=offline-csrf"


@pytest.fixture(autouse=True)
def isolate_external_io(monkeypatch):
    def unexpected_request(*args, **kwargs):
        raise AssertionError("tests must not send real HTTP requests")

    monkeypatch.setattr(core, "request", unexpected_request)
    monkeypatch.setattr(core.time, "sleep", lambda seconds: None)


def _record_actions(monkeypatch, states, *, app_error=None, cookie=COOKIE):
    actions = core.WeiboActions(cookie, Mock(), app_uid="2000000002")
    steps = []
    states = iter(states)

    def read(mid):
        assert mid == MID
        state = next(states)
        steps.append(("read", state))
        return state

    def web_write(mid, liked):
        assert mid == MID
        steps.append(("web", liked))

    def app_like(mid):
        assert mid == MID
        steps.append(("app", True))
        if app_error:
            raise app_error
        return {"attitude": "heart"}

    app = Mock()
    app.like.side_effect = app_like
    monkeypatch.setattr(actions, "_app_client", lambda: app)
    monkeypatch.setattr(actions, "is_liked", read)
    monkeypatch.setattr(actions, "_set_web_like_state", web_write)
    return actions, steps


def test_liked_post_is_cancelled_and_confirmed_before_app_like(monkeypatch):
    actions, steps = _record_actions(monkeypatch, [True, False, True])
    assert actions.refresh_app_like(MID) is True
    assert steps == [("read", True), ("web", False), ("read", False),
                     ("app", True), ("read", True)]


def test_unliked_post_submits_app_like_without_web_write(monkeypatch):
    actions, steps = _record_actions(monkeypatch, [False, True])
    assert actions.refresh_app_like(MID) is True
    assert steps == [("read", False), ("app", True), ("read", True)]


def test_unliked_post_can_use_app_without_web_csrf(monkeypatch):
    actions, steps = _record_actions(monkeypatch, [False, True], cookie="SUB=offline-account")
    assert actions.refresh_app_like(MID) is True
    assert steps == [("read", False), ("app", True), ("read", True)]


def test_liked_post_without_web_csrf_stops_before_cancelling(monkeypatch):
    actions, steps = _record_actions(monkeypatch, [True], cookie="SUB=offline-account")
    with pytest.raises(core.SignError, match="XSRF-TOKEN"):
        actions.refresh_app_like(MID)
    assert steps == [("read", True)]


def test_delayed_cancel_must_be_confirmed_before_app_like(monkeypatch):
    actions, steps = _record_actions(monkeypatch, [True, True, False, True])
    assert actions.refresh_app_like(MID) is True
    assert steps == [("read", True), ("web", False), ("read", True),
                     ("read", False), ("app", True), ("read", True)]


def test_app_failure_after_cancellation_restores_original_like(monkeypatch):
    actions, steps = _record_actions(
        monkeypatch, [True, False, True], app_error=core.SignError("App 点赞被拒绝"))
    with pytest.raises(core.SignError, match="App 点赞被拒绝.*已恢复原有点赞"):
        actions.refresh_app_like(MID)
    assert steps == [("read", True), ("web", False), ("read", False),
                     ("app", True), ("web", True), ("read", True)]


def test_app_acknowledgement_without_liked_state_remains_failure(monkeypatch):
    actions, steps = _record_actions(monkeypatch, [True, False, False, False, False, True])
    with pytest.raises(core.SignError, match="未能.*确认已赞.*已恢复原有点赞"):
        actions.refresh_app_like(MID)
    assert steps == [("read", True), ("web", False), ("read", False),
                     ("app", True), ("read", False), ("read", False),
                     ("read", False), ("web", True), ("read", True)]


def test_unknown_initial_state_does_not_invoke_app_or_web_action(monkeypatch):
    actions, steps = _record_actions(monkeypatch, [None])
    with pytest.raises(core.SignError, match="点赞前状态"):
        actions.refresh_app_like(MID)
    assert steps == [("read", None)]
