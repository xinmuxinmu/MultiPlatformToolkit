import os
import threading
from pathlib import Path

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse, JSONResponse

from modules.ai_checkin import core, xingchi_accounts
from modules.ai_checkin.xingchi_login import LOGIN as XINGCHI_LOGIN, _valid_token

UI_PATH = Path(__file__).resolve().parents[2] / "web_ui" / "modules" / "ai_checkin" / "ui.html"

router = APIRouter(prefix="/ai-checkin")

_keepalive_lock = threading.Lock()
_xingchi_action_lock = threading.Lock()
_LOGIN_ACTIVE = ("launching", "waiting", "verifying")

# 调度器由应用 lifespan 启停，导入 API 或离线测试不会执行真实签到。


def _client_presence() -> dict:
    """客户端登录态文件是否存在：给前端一句「装没装/登没登」的提示。"""
    appdata = os.environ.get("APPDATA", "")
    local = os.environ.get("LOCALAPPDATA", "")
    home = Path.home()
    checks = {
        "trae": [Path(appdata) / "TRAE SOLO CN" / "User" / "globalStorage" / "storage.json",
                 Path(appdata) / "Trae CN" / "User" / "globalStorage" / "storage.json"],
        "workbuddy": [Path(local) / "CodeBuddyExtension" / "Data" / "Public" / "auth" / "workbuddy-desktop.info",
                      Path(local) / "WorkBuddy" / "WorkBuddy.exe"],
        "workbuddy_ai": [Path(local) / "CodeBuddyExtension" / "Data" / "Public" / "auth" / "workbuddy-desktop-ai.info"],
        "zhipu": [Path(appdata) / "chatglm" / "Network" / "Cookies"],
        "doubao": [Path(local) / "Doubao"],
        "minimax": [home / ".minimax"],
        "dumate": [Path(appdata) / "qianfan-desktop-app"],
        "lobster": [Path(appdata) / "LobsterAI"],
        "qoder": [Path(appdata) / "com.qoder.app.stable", Path(appdata) / "com.qodercn.app.stable"],
    }
    return {key: any(p.exists() for p in paths) for key, paths in checks.items()}


@router.get("/", include_in_schema=False)
def page():
    return FileResponse(UI_PATH, headers={"Cache-Control": "no-store"})


@router.get("/api/state")
def state():
    try:
        accounts, account_error = xingchi_accounts.summaries(), ""
    except RuntimeError:
        accounts, account_error = [], "星驰账号文件读取失败，请检查本机账号文件"
    return {
        "config": core.load_config(),
        "platforms": core.PLATFORMS,
        "clients": _client_presence(),
        "state": core.load_state(),
        "running": core.TASK.running,
        "done": core.TASK.done,
        "version": core.VERSION,
        "config_path": str(core.CONFIG_PATH),
        "started_at": core.STARTED_AT,
        "code_mtime": core.code_mtime(),
        "xingchi_login": XINGCHI_LOGIN.snapshot(),
        "xingchi_accounts": accounts,
        "xingchi_accounts_error": account_error,
    }


@router.post("/api/save")
def save(body: dict = Body(...)):
    with core.CONFIG_LOCK:
        return _save_config(body)


def _save_config(body: dict):
    if (any(key in body for key in ("xingchi_token", "xingchi_refresh_token"))
            and XINGCHI_LOGIN.snapshot().get("stage") in _LOGIN_ACTIVE):
        return JSONResponse({"ok": False, "error": "星驰正在登录，请完成或取消登录后再修改凭据"}, status_code=409)
    cfg = core.load_config()
    for key in ("qoder_token", "qoder_cn_token", "qoder_cn_cookie",
                "xingchi_token", "xingchi_refresh_token"):
        if key in body:
            cfg[key] = str(body.get(key) or "").strip()
    if isinstance(body.get("keepalive"), bool):
        cfg["keepalive"] = body["keepalive"]
    if isinstance(body.get("platforms"), dict):
        for pid, enabled in body["platforms"].items():
            if pid in cfg["platforms"]:
                cfg["platforms"][pid] = bool(enabled)
    if isinstance(body.get("schedule"), dict):
        sched = body["schedule"]
        if "enabled" in sched:
            cfg["schedule"]["enabled"] = bool(sched["enabled"])
        text = str(sched.get("time") or "").strip()
        if core._valid_time(text):
            cfg["schedule"]["time"] = text
    core.save_config(cfg)
    return {"ok": True, "config_path": str(core.CONFIG_PATH)}


@router.get("/api/logs")
def logs(since: int = 0):
    with core.TASK.lock:
        return {
            "logs": [x for x in core.TASK.logs if x["id"] > since],
            "running": core.TASK.running,
            "done": core.TASK.done,
            "summary": core.TASK.summary,
            "seq": core.TASK.seq,
        }


@router.post("/api/run")
def run(body: dict = Body(...)):
    cfg = core.load_config()
    targets = [t for t in (body.get("targets") or []) if t in {p["id"] for p in core.PLATFORMS}]
    if not targets:
        if "qwen" in (body.get("targets") or []):
            return JSONResponse({"ok": False, "error": "千问办公没有签到任务，已从签到平台移除"}, status_code=400)
        return JSONResponse({"ok": False, "error": "没有选中任何平台"}, status_code=400)
    with _xingchi_action_lock:
        if XINGCHI_LOGIN.snapshot().get("stage") in _LOGIN_ACTIVE:
            return JSONResponse({"ok": False, "error": "星驰正在登录，请完成或取消登录后再签到"}, status_code=409)
        started = core.TASK.start(targets, cfg, dry=bool(body.get("dry")))
    return {"ok": started, "error": "" if started else "正在签到中，等它跑完"}


@router.post("/api/xingchi-login")
def xingchi_login():
    with _xingchi_action_lock, core.TASK.lock:
        if core.TASK.running:
            return {"ok": False, "stage": "error", "msg": "签到正在执行，请完成后再登录星驰"}
        started = XINGCHI_LOGIN.start()
        return {"ok": started, **XINGCHI_LOGIN.snapshot()}


@router.get("/api/xingchi-login/status")
def xingchi_login_status():
    return XINGCHI_LOGIN.snapshot()


@router.post("/api/xingchi-import")
def xingchi_import(body: dict = Body(...)):
    token, refresh = body.get("auth_token"), body.get("refresh_token", "")
    if not _valid_token(token) or not _valid_token(refresh, optional=True):
        return JSONResponse({"ok": False, "stage": "error",
                             "msg": "请填写有效的网页 auth_token 和可选 refresh_token"}, status_code=400)
    with _xingchi_action_lock, core.TASK.lock:
        if core.TASK.running:
            return JSONResponse({"ok": False, "stage": "error",
                                 "msg": "签到正在执行，请完成后再导入账号"}, status_code=409)
        snapshot = XINGCHI_LOGIN.snapshot()
        if snapshot.get("stage") in _LOGIN_ACTIVE:
            return JSONResponse({"ok": False, **snapshot}, status_code=409)
        started = XINGCHI_LOGIN.start_import(token, refresh)
        return {"ok": started, **XINGCHI_LOGIN.snapshot()}


@router.post("/api/xingchi-login/cancel")
def xingchi_login_cancel():
    return XINGCHI_LOGIN.cancel()


def _change_xingchi_account(account_id: str, enabled: bool | None):
    with _xingchi_action_lock, core.TASK.lock:
        if core.TASK.running or XINGCHI_LOGIN.snapshot().get("stage") in _LOGIN_ACTIVE:
            return JSONResponse({"ok": False, "error": "请等待签到或登录完成后再修改账号"}, status_code=409)
        try:
            changed = (xingchi_accounts.remove(account_id) if enabled is None
                       else xingchi_accounts.set_enabled(account_id, enabled))
            if not changed:
                return JSONResponse({"ok": False, "error": "星驰账号不存在，请刷新列表"}, status_code=404)
            return {"ok": True, "xingchi_accounts": xingchi_accounts.summaries()}
        except RuntimeError:
            return JSONResponse({"ok": False, "error": "星驰账号更新失败，请检查本机数据目录"}, status_code=500)


@router.post("/api/xingchi-accounts/{account_id}")
def xingchi_account_update(account_id: str, body: dict = Body(...)):
    if not isinstance(body.get("enabled"), bool):
        return JSONResponse({"ok": False, "error": "请提供账号启用状态"}, status_code=400)
    return _change_xingchi_account(account_id, body["enabled"])


@router.delete("/api/xingchi-accounts/{account_id}")
def xingchi_account_delete(account_id: str):
    return _change_xingchi_account(account_id, None)


@router.post("/api/keepalive")
def refresh_keepalive():
    if not _keepalive_lock.acquire(blocking=False):
        return JSONResponse({"ok": False, "error": "正在续期，稍等一下"}, status_code=409)
    try:
        return {"ok": True, "lines": core.keepalive()}
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"续期失败：{exc}"}, status_code=500)
    finally:
        _keepalive_lock.release()
