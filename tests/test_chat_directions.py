from pathlib import Path
import os
import socket
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "src" / "modules"))
sys.path.insert(0, str(ROOT / "src" / "modules" / "douyin_chat"))

from fastapi.testclient import TestClient  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame  # noqa: E402
from app.desktop.chat_pages import ExportPage, _mark_export_directions, _message_side  # noqa: E402
from chat_export.common import message_direction  # noqa: E402
from chat_export.weibo import normalize as normalize_weibo  # noqa: E402
from dy_backend import main as douyin_main  # noqa: E402
from dy_backend.main import _mark_message_directions  # noqa: E402
from dy_common import accounts as douyin_accounts  # noqa: E402
from taobao_chat.tool.export import to_viewer_message as normalize_taobao  # noqa: E402


def test_platform_uid_matching_produces_unambiguous_direction():
    assert message_direction("me-42", "me-42") == "outgoing"
    assert message_direction("friend-17", "me-42") == "incoming"
    assert message_direction("", "me-42") == ""
    assert message_direction("friend-17", "") == ""


def test_weibo_direct_and_group_messages_include_direction():
    direct_out = normalize_weibo({"id": 1, "sender_id": "me-42", "text": "sent"}, False, "me-42")
    direct_in = normalize_weibo({"id": 2, "sender_id": "friend-17", "text": "received"}, False, "me-42")
    group_out = normalize_weibo({"id": 3, "from_uid": "me-42", "content": "sent"}, True, "me-42")
    assert [direct_out["direction"], direct_in["direction"], group_out["direction"]] == [
        "outgoing", "incoming", "outgoing"]


def test_legacy_bilibili_and_weibo_exports_are_backfilled_for_desktop_bubbles():
    convs = [{"messages": [
        {"from": "me-42", "text": "mine"},
        {"from": "friend-17", "text": "theirs"},
        {"from": "", "text": "system"},
    ]}]
    assert _mark_export_directions(convs, "me-42") is convs
    assert [m.get("direction") for m in convs[0]["messages"]] == [
        "outgoing", "incoming", None]


def test_douyin_api_rows_use_active_account_uid_and_leave_unknown_senders_neutral():
    source = [
        {"sender_uid": "me-42", "content": "mine"},
        {"sender_uid": "friend-17", "content": "theirs"},
        {"sender_uid": "", "content": "system"},
    ]
    marked = _mark_message_directions(source, "me-42")
    assert [m.get("direction") for m in marked] == ["outgoing", "incoming", None]
    assert all("direction" not in item for item in source)


def test_taobao_dom_direction_survives_python_normalization():
    context = {"convId": "tb:shop-17", "partner": "卖家"}
    outgoing = normalize_taobao({"self": True, "sender": "买家", "text": "你好"}, context)
    incoming = normalize_taobao({"self": False, "sender": "卖家", "text": "您好"}, context)
    system = normalize_taobao({"self": False, "sender": "系统", "text": "会话已建立"}, context)
    assert [_message_side(item) for item in (outgoing, incoming, system)] == [
        "outgoing", "incoming", "neutral"]


@pytest.mark.parametrize("prefix,owner,conv_id", [
    ("/bili-chat", "me-42", "friend-17"),
    ("/weibo-chat", "me-42", "friend-17"),
    ("/taobao", "me", "tb:shop-17"),
])
def test_old_exports_render_received_left_and_sent_right(prefix, owner, conv_id):
    application = QApplication.instance() or QApplication([])
    page = ExportPage(SimpleNamespace(), prefix, "聊天记录")
    try:
        page.load_raw({"me": {"uid": owner}, "convs": [{
            "id": conv_id, "uid": conv_id, "name": "对方", "messages": [
                {"from": owner, "fromName": "我", "text": "sent"},
                {"from": conv_id, "fromName": "对方", "text": "received"},
                {"from": conv_id if prefix == "/taobao" else "", "fromName": "系统", "text": "notice"},
            ]}]})
        assert [page.messages.message_layout.itemAt(i).widget().findChild(QFrame).property("messageBubble")
                for i in range(3)] == ["outgoing", "incoming", "neutral"]
    finally:
        page.close()
        page.deleteLater()
        application.processEvents()


@pytest.fixture
def douyin_http(monkeypatch):
    """Exercise ASGI routes without startup jobs, local files or platform traffic."""
    def reject_network(*args, **kwargs):
        raise AssertionError("Chat direction tests must not access the network")

    monkeypatch.setattr(socket, "create_connection", reject_network)
    monkeypatch.setattr(douyin_main, "_get_password_hash", lambda: None)
    account = {"uid": "me-42"}
    monkeypatch.setattr(douyin_accounts, "get_active", lambda: dict(account))
    rows = [
        {"msg_id": "sent", "seq": 1, "sender_uid": "me-42", "content": "sent", "is_self": False},
        {"msg_id": "received", "seq": 2, "sender_uid": "friend-17", "content": "received"},
        {"msg_id": "notice", "seq": 3, "sender_uid": "", "content": "notice"},
    ]
    db = douyin_main.database
    monkeypatch.setattr(db, "get_conversation", lambda cid: {"conv_id": cid})
    monkeypatch.setattr(db, "get_messages", lambda *args, **kwargs: (rows, 3))
    monkeypatch.setattr(db, "get_messages_by_date", lambda *args, **kwargs: rows)
    monkeypatch.setattr(db, "get_messages_range", lambda *args, **kwargs: rows)
    monkeypatch.setattr(db, "search_messages", lambda *args, **kwargs: (rows, 3))
    monkeypatch.setattr(db, "get_message", lambda msg_id: next(row for row in rows if row["msg_id"] == msg_id))
    monkeypatch.setattr(db, "get_message_page_bounds", lambda *args: {"has_older": True, "has_newer": False})
    # Deliberately do not enter TestClient's context: startup does migrations and
    # starts background schedules, neither of which belongs to a route unit test.
    client = TestClient(douyin_main.app)
    try:
        yield client, account, rows
    finally:
        client.close()


@pytest.mark.parametrize("path", [
    "/api/conversations/conv-local/messages",
    "/api/conversations/conv-local/messages/by-date?date=2026-12-03",
    "/api/conversations/conv-local/messages/range?start_seq=0&end_seq=3",
    "/api/search?q=hello",
])
def test_douyin_message_routes_return_direction_without_changing_stored_rows(douyin_http, path):
    client, account, stored_rows = douyin_http
    response = client.get(path)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["total"] == 3
    assert [row.get("direction") for row in payload["items"]] == [
        "outgoing", "incoming", None]
    assert [_message_side(row) for row in payload["items"]] == [
        "outgoing", "incoming", "neutral"]
    assert all("direction" not in row for row in stored_rows)
    if path.endswith("/messages"):
        assert payload["has_older"] is True
        assert payload["has_newer"] is False


def test_douyin_message_detail_uses_current_account_on_each_request(douyin_http):
    client, account, stored_rows = douyin_http
    assert client.get("/api/messages/sent").json()["direction"] == "outgoing"
    account["uid"] = "friend-17"
    assert client.get("/api/messages/sent").json()["direction"] == "incoming"
    account["uid"] = ""
    unknown = client.get("/api/messages/sent").json()
    assert "direction" not in unknown
    assert _message_side(unknown) == "neutral"
    assert all("direction" not in row for row in stored_rows)
