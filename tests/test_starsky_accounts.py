from __future__ import annotations

import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.starsky import accounts, routes


def test_saved_accounts_are_publicly_metadata_only_and_switchable(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(accounts, "_seal", lambda blob: "sealed:" + blob)
    monkeypatch.setattr(accounts, "_unseal", lambda value: value.removeprefix("sealed:"))
    blob = "opaque-client-config"
    fingerprint = hashlib.sha256(b"private-token").hexdigest()

    saved = accounts.save_imported(blob, fingerprint)
    listed = accounts.list_accounts()
    assert saved["active"] is True
    assert listed["active_id"] == saved["id"]
    assert listed["accounts"] == [saved]
    assert blob not in json.dumps(listed)
    assert fingerprint not in json.dumps(listed)
    assert accounts.active_config_blob() == blob

    other = accounts.save_imported("second-config", "b" * 64, "Second")
    assert other["active"] is True
    assert accounts.active_config_blob() == "second-config"
    accounts.activate(saved["id"])
    accounts.rename(saved["id"], "Renamed")
    assert accounts.active_config_blob() == blob
    accounts.delete(saved["id"])
    assert accounts.list_accounts()["active_id"] == other["id"]
    assert accounts.use_client_login() == {"active_id": "", "uses_client_login": True}
    assert accounts.active_config_blob() is None


def test_import_route_never_returns_client_config_or_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(accounts, "_seal", lambda blob: "sealed-value")
    monkeypatch.setattr(routes, "resolve_exe", lambda path: Path("C:/StarSky/StarSky.exe"))
    client_config = "super-secret-client-config"
    fingerprint = "c" * 64
    monkeypatch.setattr(routes, "import_current_account", lambda executable: {
        "ok": True, "config_blob": client_config, "fingerprint": fingerprint
    })
    app = FastAPI()
    app.include_router(routes.router)

    with TestClient(app) as client:
        response = client.post("/starsky/api/accounts/import")
    assert response.status_code == 200
    assert response.json()["ok"] is True
    body = response.text
    assert client_config not in body
    assert fingerprint not in body
    assert "super-secret" not in body
