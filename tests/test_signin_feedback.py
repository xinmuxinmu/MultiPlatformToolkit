"""Regression checks for per-platform results, settings and fans-task feedback."""
from copy import deepcopy
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QCheckBox
from app.desktop.simple_task_pages import SigninSimplePage, _format_signin_result
from modules.signin import core


def _result():
    return {"total": 0, "ok": 0, "already": 0, "fail": 0, "items": []}


def _fans_page(status, missing=False):
    return ("https://page.star.weibo.com/z/bigFans", "st-test", {
        "today": {"status": status, "text": "待打卡" if status == 1 else "打卡",
                  "addtime": core.time.strftime("%Y%m%d")},
        "inter_list": [
            {"title": "博文互动", "action_text": "去互动" if missing else "已完成",
             "disabled": False if missing else True},
            {"title": "消息互动", "action_text": "已完成", "disabled": True}],
    })


def test_fans_waits_for_progress_before_punching(monkeypatch):
    signer = core.WeiboSenior({"fans_blogger_uid": "1", "fans_fans_uid": "2"}, lambda *a: None)
    pages = iter([_fans_page(1, True), _fans_page(2)])
    monkeypatch.setattr(signer, "_fans_page", lambda *a: next(pages))
    waits, calls = [], []
    monkeypatch.setattr(core.time, "sleep", waits.append)
    monkeypatch.setattr(core, "request", lambda *a, **kw: calls.append((a, kw)) or (
        200, {}, '{"ok":1,"data":{"code":1}}'))
    result = _result()
    assert signer._do_fans_task("SUB=test", result) is True
    assert waits == [5]
    assert len(calls) == 1
    assert result["ok"] == 1


def test_fans_pending_reports_the_actual_missing_interaction(monkeypatch):
    signer = core.WeiboSenior({"fans_blogger_uid": "1", "fans_fans_uid": "2"}, lambda *a: None)
    monkeypatch.setattr(signer, "_fans_page", lambda *a: _fans_page(1, True))
    monkeypatch.setattr(core.time, "sleep", lambda _: None)
    monkeypatch.setattr(core, "request", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not punch")))
    result = _result()
    assert signer._do_fans_task("SUB=test", result) is False
    assert result["fail"] == 1
    text = _format_signin_result({"weibo": result}, [], ["weibo"])
    assert "铁粉打卡：失败" in text
    assert "未完成：博文互动" in text
    assert "未完成：消息互动" not in text


@pytest.mark.parametrize("disabled", [True, 1, "true", "1"])
def test_fans_disabled_button_does_not_complete_pending_interaction(monkeypatch, disabled):
    logs = []
    signer = core.WeiboSenior({"fans_blogger_uid": "1", "fans_fans_uid": "2"},
                              lambda level, message: logs.append(message))
    page = _fans_page(1, True)
    page[2]["inter_list"][0]["disabled"] = disabled
    monkeypatch.setattr(signer, "_fans_page", lambda *a: deepcopy(page))
    monkeypatch.setattr(core.time, "sleep", lambda _: None)
    daytime = list(core.time.localtime())
    daytime[3:6] = [12, 0, 0]
    monkeypatch.setattr(core.time, "localtime", lambda *a: core.time.struct_time(daytime))
    monkeypatch.setattr(core, "request", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("pending interaction must not submit any request")))
    result = _result()
    assert signer._do_fans_task("SUB=test", result) is False
    assert result["fail"] == 1
    assert result["ok"] == result["already"] == 0
    feedback = "\n".join(logs + [item["msg"] for item in result["items"]])
    assert "未完成：博文互动" in feedback
    assert "博文互动✓" not in feedback
    assert "互动已完成" not in feedback


@pytest.mark.parametrize("has_list", [False, True], ids=["missing", "empty"])
def test_fans_missing_interaction_progress_is_unknown(monkeypatch, has_list):
    logs = []
    signer = core.WeiboSenior({"fans_blogger_uid": "1", "fans_fans_uid": "2"},
                              lambda level, message: logs.append(message))
    page = _fans_page(1, True)
    if has_list:
        page[2]["inter_list"] = []
    else:
        page[2].pop("inter_list")
    monkeypatch.setattr(signer, "_fans_page", lambda *a: deepcopy(page))
    monkeypatch.setattr(core.time, "sleep", lambda _: None)
    daytime = list(core.time.localtime())
    daytime[3:6] = [12, 0, 0]
    monkeypatch.setattr(core.time, "localtime", lambda *a: core.time.struct_time(daytime))
    monkeypatch.setattr(core, "request", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("unknown interaction progress must not submit any request")))
    result = _result()
    assert signer._do_fans_task("SUB=test", result) is False
    assert result["fail"] == 1
    assert result["ok"] == result["already"] == 0
    feedback = "\n".join(logs + [item["msg"] for item in result["items"]])
    assert "未获取到" in feedback and "互动进度" in feedback
    assert "互动已完成" not in feedback


def test_negative_punch_business_code_is_not_success(monkeypatch):
    signer = core.WeiboSenior({"fans_blogger_uid": "1", "fans_fans_uid": "2"}, lambda *a: None)
    monkeypatch.setattr(signer, "_fans_page", lambda *a: _fans_page(2))
    monkeypatch.setattr(core, "request", lambda *a, **kw: (
        200, {}, '{"ok":1,"data":{"code":-1,"error":"条件未满足"}}'))
    result = _result()
    assert signer._do_fans_task("SUB=test", result) is False
    assert result["ok"] == 0
    assert result["fail"] == 1


def test_fans_does_not_substitute_other_authors_topic_posts(monkeypatch):
    signer = core.WeiboSenior({"fans_enable": True, "fans_blogger_uid": "1",
                              "fans_fans_uid": "2"}, lambda *a: None)
    monkeypatch.setattr(signer, "_fans_blog_complete", lambda *a, **kw: False)
    monkeypatch.setattr(core.WeiboActions, "fetch_user_posts", lambda *a, **kw: [])
    monkeypatch.setattr(core, "load_liked", lambda: {"old": 123})
    monkeypatch.setattr(signer, "_fetch_topics", lambda *a: (_ for _ in ()).throw(AssertionError("no substitute")))
    result = _result()
    assert signer._do_blogger_like("SUB=test", result) is False
    assert result["already"] == 0
    assert result["items"][0]["state"] == "skipped"


def test_running_a_different_platform_keeps_previous_conclusion(monkeypatch):
    class Signer:
        def __init__(self, cfg, log):
            pass

        def run(self):
            return {"ok": 0, "already": 1, "fail": 0}

    task = core.Task()
    task.summary = {"pojie": {"ok": 1, "fail": 0}, "tieba": {"error": "旧结果"}}
    monkeypatch.setattr(core, "SIGNERS", {"tieba": (Signer, "百度贴吧")})
    with patch.object(core.threading, "Thread"):
        assert task.start(["tieba"], {})
    assert task.summary == {"pojie": {"ok": 1, "fail": 0}}
    task._run_target("tieba", {})
    assert task.summary["pojie"]["ok"] == 1
    assert task.summary["tieba"]["already"] == 1
    assert "吾爱破解：成功 1" in _format_signin_result(task.summary, [], ["pojie"])


def test_missing_platform_result_is_not_falsely_acknowledged():
    text = _format_signin_result({"weibo": {"ok": 1}}, [], ["tieba"])
    assert "百度贴吧：尚无执行结果" in text
    assert "已返回结果" not in text


def test_tieba_counts_web_already_signed_and_keeps_failure_reason(monkeypatch):
    signer = core.TiebaSenior({"cookie": "other=test"}, lambda *a: None)
    monkeypatch.setattr(signer, "_get_tbs", lambda: "tbs")
    monkeypatch.setattr(signer, "_get_forums", lambda: [
        {"forum_id": "1", "forum_name": "甲吧", "is_sign": "0"},
        {"forum_id": "2", "forum_name": "乙吧", "is_sign": "0"}])
    monkeypatch.setattr(signer, "_sign_web", lambda _, name: (
        ("already", "今天已经签过了") if name == "甲吧" else ("fail", "需要验证码")))
    monkeypatch.setattr(core, "sleep_between", lambda *a: None)
    result = signer.run()
    assert result["already"] == 1
    assert result["fail"] == 1
    text = _format_signin_result({"tieba": result}, [], ["tieba"])
    assert "已签 1，失败 1" in text
    assert "乙吧：失败 — 需要验证码" in text


class Api:
    def __init__(self):
        self.posts = []

    def post(self, path, callback=None, **kwargs):
        self.posts.append((path, callback, kwargs))


def test_fourth_card_edits_only_the_selected_platform_and_saves_before_run():
    app = QApplication.instance() or QApplication([])
    api = Api()
    page = SigninSimplePage(api, target="weibo")
    try:
        config = {"weibo": {"cookie": "SUB=test", "fans_enable": False, "group_enable": False},
                  "tieba": {"cookie": "other"}}
        page._render_login({"config": config})
        assert set(page.settings.value()) == {"weibo"}
        checkbox = page.settings.findChild(QCheckBox, "config_weibo_fans_enable")
        checkbox.setChecked(True)
        page._render_login({"config": deepcopy(config)})
        assert page.settings.value()["weibo"]["fans_enable"] is True
        assert page.start()
        path, saved, request = api.posts.pop(0)
        assert path == "/signin/api/save"
        assert set(request["body"]) == {"weibo"}
        assert request["body"]["weibo"]["fans_enable"] is True
        assert api.posts == []
        saved({"ok": True})
        path, _, request = api.posts.pop(0)
        assert path == "/signin/api/run"
        assert request["body"] == {"targets": ["weibo"]}
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
