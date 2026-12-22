"""福利签到模块的本地 API。"""
from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from . import core, login

router = APIRouter(prefix="/welfare", tags=["welfare"])


def _error(exc: Exception):
    if isinstance(exc, core.BusyError):
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    if isinstance(exc, (core.WelfareError, ValueError)):
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": False, "error": f"处理失败：{exc}"}, status_code=500)


def _platform(value) -> str:
    if not isinstance(value, str) or value not in core.PLATFORM_IDS:
        raise core.WelfareError("平台参数无效")
    return value


@router.get("/api/state")
def state(platform: str = ""):
    try:
        return core.state(_platform(platform))
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@router.post("/api/save")
def save(body: dict = Body(...)):
    try:
        platform = _platform(body.get("platform"))
        config = core.save_config(platform, body.get("config") or {})
        return {"ok": True, "config": config, "config_path": str(core.CONFIG_PATH)}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@router.post("/api/run")
def run(body: dict = Body(...)):
    try:
        platform = _platform(body.get("platform"))
        started = core.start(platform)
        return {"ok": started, "error": "" if started else "正在跑，等它结束"}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@router.post("/api/run-all")
def run_all(body: dict | None = Body(default=None)):
    """一键执行：启动请求里 platforms 指定的平台（不传则全部）；未配置或运行中的平台单独列出。"""
    try:
        platforms = None
        if isinstance(body, dict) and body.get("platforms") is not None:
            raw = body.get("platforms")
            if not isinstance(raw, list):
                raise core.WelfareError("platforms 参数必须是平台 id 列表")
            platforms = [_platform(item) for item in raw]
        result = core.start_all() if platforms is None else core.start_all(platforms)
        return {"ok": True, **result}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@router.post("/api/refresh")
def refresh(body: dict = Body(...)):
    try:
        platform = _platform(body.get("platform"))
        return core.refresh(platform)
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@router.get("/api/logs")
def logs(platform: str = "", since: int = 0):
    try:
        t = core.task(_platform(platform))
        return t.snapshot(since)
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def _login_error(exc: Exception, action: str):
    if isinstance(exc, core.WelfareError):
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": False, "error": f"{action}：{exc}"}, status_code=500)


@router.post("/api/login/qr-start")
def login_qr_start(body: dict = Body(...)):
    """酷狗 App 扫码登录：取一张二维码。"""
    try:
        platform = _platform(body.get("platform"))
        return {"ok": True, **login.qr_start(platform)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "获取二维码失败")


@router.get("/api/login/qr-poll")
def login_qr_poll(platform: str = "", key: str = ""):
    """酷狗 App 扫码登录：查询扫码状态，确认后把账号写入配置。"""
    try:
        platform = _platform(platform)
        return {"ok": True, **login.qr_poll(platform, key)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "查询扫码状态失败")


@router.post("/api/login/start")
def login_start(body: dict = Body(...)):
    """浏览器快捷登录：用专用 profile 打开登录页。"""
    try:
        platform = _platform(body.get("platform"))
        return {"ok": True, **login.browser_start(platform)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "打开登录窗口失败")


@router.post("/api/login/grab")
def login_grab(body: dict = Body(...)):
    """浏览器快捷登录：读取 Cookie、校验并写入配置。"""
    try:
        platform = _platform(body.get("platform"))
        return {"ok": True, **login.browser_grab(platform)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "读取登录态失败")


@router.get("/api/login/status")
def login_status(platform: str = ""):
    """浏览器快捷登录：当前登录会话状态。"""
    try:
        platform = _platform(platform)
        return {"ok": True, **login.browser_status(platform)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "查询登录状态失败")


@router.post("/api/login/submit")
def login_submit(body: dict = Body(...)):
    """账号密码 / App token 类平台的快捷登录：校验通过后直接写入配置。"""
    try:
        platform = _platform(body.get("platform"))
        values = body.get("values") if isinstance(body.get("values"), dict) else {}
        return {"ok": True, **login.form_submit(platform, values)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "快捷登录失败")