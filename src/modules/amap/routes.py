"""Local Amap login and supported automation; no credential import API."""
import re
from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from . import core
from .activity import AmapError

router = APIRouter(prefix="/amap", tags=["amap"])


def _call(operation):
    try:
        return operation()
    except core.BusyError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=409)
    except core.ActivityReadError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=502)
    except AmapError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "高德资料处理失败，请稍后重试。"}, status_code=500)


@router.get("/api/state")
def state():
    return _call(core.SERVICE.state)


@router.post("/api/refresh")
def refresh(body: object = Body(...)):
    if not isinstance(body, dict) or body:
        return JSONResponse({"ok": False, "error": "刷新请求不接受额外参数。"}, status_code=400)
    return _call(core.SERVICE.refresh)


def _empty(body, operation):
    if not isinstance(body, dict) or body:
        return JSONResponse({"ok": False, "error": "该操作仅接受空对象。"}, status_code=400)
    return _call(operation)


def _attempt(body, operation):
    if (not isinstance(body, dict) or set(body) != {"login_id"}
            or not isinstance(body["login_id"], str)
            or not re.fullmatch(r"[a-f0-9]{32}", body["login_id"])):
        return JSONResponse({"ok": False, "error": "登录请求格式无效，请重新扫码。"}, status_code=400)
    return _call(lambda: operation(body["login_id"]))


def _account_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        return JSONResponse({"ok": False, "error": "高德账号标识无效，请刷新账号列表。"}, status_code=400)
    return None


@router.post("/api/login/start")
def login_start(body: object = Body(...)):
    return _empty(body, core.SERVICE.login_start)


@router.post("/api/login/poll")
def login_poll(body: object = Body(...)):
    return _attempt(body, core.SERVICE.login_poll)


@router.post("/api/login/cancel")
def login_cancel(body: object = Body(...)):
    return _attempt(body, core.SERVICE.login_cancel)


@router.post("/api/login/check")
def check_login(body: object = Body(...)):
    return _empty(body, core.SERVICE.check_login)


@router.post("/api/logout")
def logout(body: object = Body(...)):
    return _empty(body, core.SERVICE.logout)


@router.get("/api/accounts")
def accounts():
    return _call(core.SERVICE.list_accounts)


@router.post("/api/accounts/{account_id}/active")
def activate_account(account_id: str, body: object = Body(...)):
    invalid = _account_id(account_id)
    if invalid:
        return invalid
    if not isinstance(body, dict) or body:
        return JSONResponse({"ok": False, "error": "切换账号请求仅接受空对象。"}, status_code=400)
    return _call(lambda: core.SERVICE.activate_account(account_id))


@router.delete("/api/accounts/{account_id}")
def remove_account(account_id: str):
    invalid = _account_id(account_id)
    if invalid:
        return invalid
    return _call(lambda: core.SERVICE.remove_account(account_id))


@router.post("/api/run")
def run(body: object = Body(...)):
    return _empty(body, core.SERVICE.run)


@router.post("/api/automation")
def automation(body: object = Body(...)):
    return _call(lambda: core.SERVICE.configure_automation(body))
