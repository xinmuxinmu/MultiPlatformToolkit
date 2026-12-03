"""Account edits stay bound to the platform selected by the user."""
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest
from PySide6.QtWidgets import QApplication

from app.desktop.account_manager_dialog import AccountManagerDialog


class PendingApi:
    def __init__(self):
        self.requests = []

    def get(self, path, callback=None, **kwargs):
        self.call("GET", path, callback, **kwargs)

    def call(self, method, path, callback=None, **kwargs):
        self.requests.append((method, path, callback, kwargs))

    def finish(self, index, data=None, *, ok=True):
        _method, _path, callback, kwargs = self.requests[index]
        if ok and callback:
            callback(data or {})
        if kwargs.get("done"):
            kwargs["done"]()


@pytest.fixture
def dialog():
    app = QApplication.instance() or QApplication([])
    api = PendingApi()
    widget = AccountManagerDialog(api)
    widget.refresh()
    api.finish(0, {"platforms": [
        {"id": "qq_music", "name": "QQ 音乐", "fields": {"cookie": "Cookie"}},
        {"id": "netease_fans", "name": "网易云音乐", "fields": {"cookie": "Cookie"}},
    ]})
    yield widget, api
    widget.close()
    widget.deleteLater()
    app.processEvents()


def account_data(platform="QQ 音乐", account_id="qq-one"):
    return {"name": platform, "active_id": account_id, "accounts": [
        {"id": account_id, "name": platform + "个人号", "active": True,
         "credential_fields": ["cookie"]},
    ]}


def test_out_of_order_platform_response_cannot_replace_current_accounts(dialog):
    widget, api = dialog
    assert not widget.save_button.isEnabled()
    widget.platform.setCurrentIndex(1)
    api.finish(2, account_data("网易云音乐", "netease-one"))
    api.finish(1, account_data())

    assert widget._platform_id == "netease_fans"
    assert widget.selected_id == "netease-one"
    assert "网易云音乐" in widget.name.text()
    widget.name.setText("改名")
    widget._save()
    assert api.requests[-1][1] == "/api/cookie-accounts/netease_fans/netease-one"


def test_saving_freezes_account_selection_until_followup_read_finishes(dialog):
    widget, api = dialog
    api.finish(1, account_data())
    widget._credential_inputs["cookie"].setText("uin=example; skey=private")
    widget._save()
    assert not widget.platform.isEnabled()
    assert not widget.account_list.isEnabled()
    assert not widget.new_button.isEnabled()
    assert not widget.refresh_button.isEnabled()
    assert api.requests[2][3]["body"]["credentials"] == {"cookie": "uin=example; skey=private"}

    api.finish(2, {"ok": True})
    assert not widget.save_button.isEnabled()
    api.finish(3, account_data())
    assert widget.save_button.isEnabled()
    assert widget.platform.isEnabled()
    assert widget.account_list.isEnabled()
    assert not widget.activate_button.isEnabled()
    assert widget._credential_inputs["cookie"].text() == ""


def test_failed_save_restores_actions_without_forgetting_current_account(dialog):
    widget, api = dialog
    api.finish(1, account_data())
    widget._save()
    api.finish(2, ok=False)
    assert widget.selected_id == "qq-one"
    assert widget.save_button.isEnabled()
    assert widget.delete_button.isEnabled()
    assert not widget.activate_button.isEnabled()
    assert widget.platform.isEnabled()


def test_failed_account_load_can_be_retried(dialog):
    widget, api = dialog
    api.finish(1, ok=False)
    assert "读取失败" in widget.status.text()
    assert widget.refresh_button.isEnabled()
    widget.refresh()
    assert api.requests[-1][1] == "/api/cookie-accounts"
