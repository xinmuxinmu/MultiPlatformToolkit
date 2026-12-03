"""Native account actions through real management routes and a persistent vault.

Only upstream authorization and OS encryption are isolated. Page controls, HTTP
routes, account identities, selection, and deletion use their real code paths.
"""
import base64
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication

from app.desktop.ai_gateway_page import AIGatewayPage
from app import file_io
from modules.ai_gateway import routes, store as account_store
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway, default_providers


PROVIDERS = default_providers()
LOGIN_IDS = tuple(pid for pid, provider in PROVIDERS.items()
                  if provider.capabilities.get("login"))
CHECKIN_IDS = tuple(pid for pid, provider in PROVIDERS.items()
                    if provider.capabilities.get("checkin"))


class RouteApi:
    """Synchronous desktop transport whose requests hit the actual router."""

    base_url = "http://127.0.0.1:18765"

    def __init__(self, client):
        self.client, self.responses = client, []

    def call(self, method, path, callback=None, *, body=None, done=None,
             error=None, params=None, **_):
        response = self.client.request(method, path, json=body, params=params)
        self.responses.append(response)
        try:
            if response.is_success:
                if callback:
                    callback(response.json())
            elif error:
                error("test transport request failed")
            else:
                pytest.fail(f"{method} {path} failed with {response.status_code}")
        finally:
            if done:
                done()

    def get(self, path, callback=None, **kwargs):
        self.call("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self.call("POST", path, callback, **kwargs)


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(account_store, "seal", lambda value: base64.b64encode(
        json.dumps(value).encode()).decode())
    monkeypatch.setattr(account_store, "unseal", lambda value: json.loads(
        base64.b64decode(value)))
    store = account_store.AccountStore(tmp_path / "accounts.json")
    providers = default_providers()
    gateway = Gateway(store=store, providers=providers)
    monkeypatch.setattr(gateway, "models", lambda: [])
    monkeypatch.setattr(routes, "GATEWAY", gateway)
    app = FastAPI()
    app.add_exception_handler(GatewayError, routes.error_response)
    app.include_router(routes.router)
    with TestClient(app, base_url=RouteApi.base_url,
                    client=("127.0.0.1", 44000)) as client:
        api = RouteApi(client)
        page = AIGatewayPage(api)
        page.refresh()
        yield page, api, gateway, providers
        for dialog in list(page.dialogs):
            dialog.reject()
        page.close()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()


def select_provider(page, provider_id):
    index = page.platform.findData(provider_id)
    assert index >= 0
    page.platform.setCurrentIndex(index)


def select_account(page, account_id):
    for index in range(page.accounts.topLevelItemCount()):
        item = page.accounts.topLevelItem(index)
        if item.data(0, Qt.ItemDataRole.UserRole)["id"] == account_id:
            page.accounts.setCurrentItem(item)
            return
    pytest.fail("Expected account was not listed in the native page")


@pytest.mark.parametrize("provider_id", tuple(PROVIDERS))
def test_each_provider_can_add_manage_and_delete_distinct_accounts(
        workflow, monkeypatch, provider_id):
    page, api, gateway, providers = workflow
    provider = providers[provider_id]
    select_provider(page, provider_id)
    rows = [{"external_id": f"user-{number}", "label": f"Account {number}",
             "credential": {"token": f"private-test-token-{number}"}}
            for number in (1, 2)]
    if provider.capabilities.get("local_import"):
        importer = Mock(side_effect=[[row] for row in rows])
        monkeypatch.setattr(provider, "import_local", importer)
        assert page.local.isEnabled()
        page.import_local()
        page.import_local()
    else:
        assert provider.capabilities.get("credential_import")
        importer = Mock(side_effect=rows)
        monkeypatch.setattr(provider, "import_credential", importer)
        assert page.credentials.isEnabled()
        for number in (1, 2):
            page.import_credentials()
            dialog = page.dialogs[-1]
            dialog.authorization.setText(f"Basic private-test-authorization-{number}")
            dialog.user_id.setText(f"user-{number}")
            dialog.import_credential()
            assert dialog.closed
            assert not dialog.authorization.text()
    assert importer.call_count == 2
    accounts = gateway.store.accounts(provider_id)
    assert len(accounts) == 2
    first, second = accounts
    assert first["id"] != second["id"]
    assert page.accounts.topLevelItemCount() == 2
    assert gateway.store.credential(first["id"])["token"] == "private-test-token-1"
    assert gateway.store.credential(second["id"])["token"] == "private-test-token-2"
    assert [gateway.select_account(provider_id)["id"] for _ in range(4)] == [
        first["id"], second["id"], first["id"], second["id"]]
    select_account(page, first["id"])
    page.toggle_account()
    assert not gateway.store.accounts(provider_id)[0]["enabled"]
    assert gateway.select_account(provider_id)["id"] == second["id"]
    with pytest.raises(GatewayError) as disabled:
        gateway.select_account(provider_id, first["id"])
    assert disabled.value.code == "account_not_found"
    select_account(page, second["id"])
    page.remove_account()
    assert [row["id"] for row in gateway.store.accounts(provider_id)] == [first["id"]]
    assert gateway.store.credential(first["id"])["token"] == "private-test-token-1"
    select_account(page, first["id"])
    page.remove_account()
    page.refresh()
    assert page.accounts.topLevelItemCount() == 0
    assert gateway.store.was_managed(provider_id)
    with pytest.raises(GatewayError) as missing:
        gateway.select_account(provider_id)
    assert missing.value.code == "no_accounts"
    reopened = account_store.AccountStore(gateway.store.path)
    assert reopened.accounts(provider_id) == []
    assert reopened.was_managed(provider_id)
    assert not any("private-test-token-" in response.text for response in api.responses)


@pytest.mark.parametrize("provider_id", LOGIN_IDS)
def test_each_qr_provider_adds_two_accounts_from_the_native_login_dialog(
        workflow, monkeypatch, provider_id):
    page, _api, gateway, providers = workflow
    provider = providers[provider_id]
    monkeypatch.setattr(provider, "start_login", Mock(return_value={
        "auth_url": "https://official.invalid/login", "expires_in": 60}))
    monkeypatch.setattr(provider, "poll_login", Mock(side_effect=[
        {"status": "authorized", "external_id": f"user-{number}",
         "label": f"Account {number}", "credential": {"token": f"secret-{number}"}}
        for number in (1, 2)]))
    select_provider(page, provider_id)
    assert page.login.isEnabled()
    for _ in range(2):
        page.start_login()
        dialog = page.dialogs[-1]
        dialog.poll()
        assert dialog.closed
        assert not dialog.timer.isActive()
    assert len(gateway.store.accounts(provider_id)) == 2
    assert page.accounts.topLevelItemCount() == 2
    assert gateway.sessions == {}


@pytest.mark.parametrize("provider_id", CHECKIN_IDS)
def test_each_checkin_provider_receives_only_enabled_saved_account_credentials(
        workflow, monkeypatch, provider_id):
    _page, _api, gateway, providers = workflow
    provider = providers[provider_id]
    accounts = [gateway.store.upsert(provider_id, {"token": f"token-{number}"},
                                     f"user-{number}", f"Account {number}")
                for number in (1, 2, 3)]
    gateway.store.update(accounts[1]["id"], enabled=False)
    seen = []

    def checkin(credential, dry=False):
        seen.append(credential["token"])
        credential["token"] += "-refreshed"
        return {"status": "success", "message": "complete"}

    monkeypatch.setattr(provider, "checkin", checkin)
    result = gateway.checkin(provider_id)
    assert seen == ["token-1", "token-3"]
    assert len(result["accounts"]) == 2
    assert gateway.store.credential(accounts[0]["id"])["token"] == "token-1-refreshed"
    assert gateway.store.credential(accounts[1]["id"])["token"] == "token-2"
    assert gateway.store.credential(accounts[2]["id"])["token"] == "token-3-refreshed"


def test_vault_write_retries_a_transient_windows_lock(tmp_path, monkeypatch):
    store = account_store.AccountStore(tmp_path / "accounts.json")
    previous = {"version": 1, "accounts": [], "managed_providers": []}
    store._write(previous)
    real_replace, attempts = file_io.os.replace, []

    def replace(source, destination):
        attempts.append(True)
        if len(attempts) <= 2:
            assert json.loads(store.path.read_text(encoding="utf-8")) == previous
            error = PermissionError("test antivirus sharing lock")
            error.winerror = 5
            raise error
        return real_replace(source, destination)

    monkeypatch.setattr(file_io.os, "replace", replace)
    monkeypatch.setattr(file_io.time, "sleep", lambda _: None)
    store._write({**previous, "managed_providers": ["workbuddy"]})
    assert len(attempts) == 3
    assert store.was_managed("workbuddy")
    assert list(tmp_path.glob("*.tmp")) == []


def test_vault_write_preserves_accounts_and_cleans_temp_after_persistent_lock(
        tmp_path, monkeypatch):
    store = account_store.AccountStore(tmp_path / "accounts.json")
    previous = {"version": 1, "accounts": [], "managed_providers": ["trae"]}
    store._write(previous)
    error = PermissionError("test antivirus sharing lock")
    error.winerror = 32
    replace = Mock(side_effect=error)
    monkeypatch.setattr(file_io.os, "replace", replace)
    monkeypatch.setattr(file_io.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        store._write({**previous, "managed_providers": []})
    assert replace.call_count == 5
    assert json.loads(store.path.read_text(encoding="utf-8")) == previous
    assert list(tmp_path.glob("*.tmp")) == []
