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


def _schedule_client():
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def test_task_info_reports_enabled_state_from_status_text(monkeypatch):
    import types
    monkeypatch.setattr(routes, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(routes, "_run_quiet", lambda *a, **k: (0, "任务名: StarSky自动签到\n状态: 就绪\n任务要运行: python.exe checkin.py\n"))
    info = routes._task_info()
    assert info["exists"] is True and info["enabled"] is True
    monkeypatch.setattr(routes, "_run_quiet", lambda *a, **k: (0, "任务名: StarSky自动签到\n状态: 已禁用\n"))
    info = routes._task_info()
    assert info["exists"] is True and info["enabled"] is False
    monkeypatch.setattr(routes, "_run_quiet", lambda *a, **k: (0, "TaskName: StarSky自动签到\nStatus: Disabled\n"))
    assert routes._task_info()["enabled"] is False
    monkeypatch.setattr(routes, "_run_quiet", lambda *a, **k: (1, "not found"))
    info = routes._task_info()
    assert info["exists"] is False and info["enabled"] is False


def test_schedule_disable_keeps_task_and_enable_creates_it(monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "_task_info", lambda: {
        "exists": True, "enabled": True, "info": {"状态": "就绪"}, "legacy": False, "error": ""})
    monkeypatch.setattr(routes, "_run_schtasks", lambda args, timeout=30: (calls.append(args) or (0, "SUCCESS")))
    with _schedule_client() as client:
        disabled = client.post("/starsky/api/schedule", json={"enabled": False})
        assert disabled.status_code == 200
        assert disabled.json()["ok"] is True and disabled.json()["enabled"] is False
        assert calls == [["/Change", "/TN", routes.TASK_NAME, "/DISABLE"]]
        calls.clear()
        enabled = client.post("/starsky/api/schedule", json={"time": "09:30", "enabled": True})
        assert enabled.status_code == 200
        assert enabled.json()["enabled"] is True and enabled.json()["time"] == "09:30"
        assert calls[0][0] == "/Create" and "/F" in calls[0]
        calls.clear()
        legacy_compatible = client.post("/starsky/api/schedule", json={"time": "09:30"})
        assert legacy_compatible.status_code == 200 and legacy_compatible.json()["enabled"] is True
        assert calls and calls[0][0] == "/Create"


def test_schedule_disable_noops_without_task_or_when_already_disabled(monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "_run_schtasks", lambda args, timeout=30: (calls.append(args) or (0, "")))
    with _schedule_client() as client:
        monkeypatch.setattr(routes, "_task_info", lambda: {"exists": False, "enabled": False, "info": {}})
        r = client.post("/starsky/api/schedule", json={"enabled": False})
        assert r.status_code == 200 and r.json()["enabled"] is False
        monkeypatch.setattr(routes, "_task_info", lambda: {"exists": True, "enabled": False, "info": {}})
        r = client.post("/starsky/api/schedule", json={"enabled": False})
        assert r.status_code == 200 and r.json()["enabled"] is False
    assert calls == []


def test_schedule_validation_and_uac_cancel(monkeypatch):
    monkeypatch.setattr(routes, "_task_info", lambda: {"exists": True, "enabled": True, "info": {}})
    with _schedule_client() as client:
        assert client.post("/starsky/api/schedule", json={"enabled": "false"}).status_code == 400
        assert client.post("/starsky/api/schedule", json={"time": "25:00", "enabled": True}).status_code == 400
        monkeypatch.setattr(routes, "_run_schtasks", lambda args, timeout=30: (1223, ""))
        r = client.post("/starsky/api/schedule", json={"enabled": False})
        assert r.status_code == 403 and "未停用" in r.json()["error"]
        monkeypatch.setattr(routes, "_run_schtasks", lambda args, timeout=30: (1, "denied"))
        r = client.post("/starsky/api/schedule", json={"enabled": False})
        assert r.status_code == 500 and "denied" in r.json()["error"]
