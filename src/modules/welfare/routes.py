"""福利签到模块的本地 API。"""
from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from . import core, kugou_wechat, login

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


@router.post("/api/stop")
def stop(body: dict = Body(...)):
    try:
        platform = _platform(body.get("platform"))
        requested = core.stop(platform)
        return {"ok": True, "stop_requested": requested, **core.task(platform).snapshot()}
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
    """从对应平台获取官方登录二维码。"""
    try:
        platform = _platform(body.get("platform"))
        return {"ok": True, **login.qr_start(platform)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "获取二维码失败")


@router.get("/api/login/qr-poll")
def login_qr_poll(platform: str = "", key: str = ""):
    """查询扫码状态，核验对应平台身份后保存。"""
    try:
        platform = _platform(platform)
        return {"ok": True, **login.qr_poll(platform, key)}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "查询扫码状态失败")


@router.post("/api/login/qr-cancel")
def login_qr_cancel(body: dict = Body(...)):
    try:
        platform = _platform(body.get("platform"))
        return {"ok": True, **login.qr_cancel(platform, body.get("key") or "")}
    except Exception as exc:  # noqa: BLE001
        return _login_error(exc, "取消扫码失败")


@router.get("/api/login/wechat/accounts")
def wechat_accounts():
    try:
        return {"ok": True, "accounts": kugou_wechat.accounts()}
    except core.WelfareError as exc:
        return _login_error(exc, "读取提现账号失败")
    except Exception:
        return JSONResponse({"ok": False, "error": "读取提现账号失败，请稍后重试"}, status_code=500)


@router.post("/api/login/sms-send")
def login_sms_send(body: dict = Body(...)):
    try:
        platform = _platform(body.get("platform"))
        options = {"agreed": body.get("agreed") is True} if platform == "telecom" else {}
        return {"ok": True, **login.sms_send(platform, body.get("phone") or "", **options)}
    except core.WelfareError as exc:
        return _login_error(exc, "发送验证码失败")
    except Exception:
        return JSONResponse({"ok": False, "error": "短信请求结果未确认，请勿连续重发"}, status_code=500)


@router.post("/api/login/sms-confirm")
def login_sms_confirm(body: dict = Body(...)):
    try:
        return {"ok": True, **login.sms_confirm(_platform(body.get("platform")),
                                                  body.get("key") or "", body.get("code") or "")}
    except core.WelfareError as exc:
        return _login_error(exc, "短信登录失败")
    except Exception:
        return JSONResponse({"ok": False, "error": "登录结果未确认，请先刷新账号状态"}, status_code=500)


@router.post("/api/login/sms-cancel")
def login_sms_cancel(body: dict = Body(...)):
    try:
        return {"ok": True, **login.sms_cancel(_platform(body.get("platform")), body.get("key") or "")}
    except core.WelfareError as exc:
        return _login_error(exc, "停止短信登录失败")
    except Exception:
        return JSONResponse({"ok": False, "error": "未能确认短信会话已停止，请先刷新账号状态"}, status_code=500)


@router.post("/api/login/wechat/start")
def wechat_start(body: dict = Body(...)):
    try:
        mode = body.get("mode") or "auth"
        if mode not in ("auth", "login"):
            raise core.WelfareError("微信扫码模式无效")
        if mode == "login":
            return {"ok": True, **kugou_wechat.create(body.get("userid") or "", mode=mode)}
        return {"ok": True, **kugou_wechat.create(body.get("userid") or "")}
    except core.WelfareError as exc:
        return _login_error(exc, "获取微信二维码失败")
    except Exception:
        return JSONResponse({"ok": False, "error": "获取微信二维码失败，请稍后重试"}, status_code=500)


@router.get("/api/login/wechat/poll")
def wechat_poll(key: str = ""):
    try:
        return {"ok": True, **kugou_wechat.poll(key)}
    except core.WelfareError as exc:
        return _login_error(exc, "查询微信扫码状态失败")
    except Exception:
        return JSONResponse({"ok": False, "error": "查询微信扫码状态失败，请稍后重试"}, status_code=500)


@router.post("/api/login/wechat/cancel")
def wechat_cancel(body: dict = Body(...)):
    try:
        return {"ok": True, **kugou_wechat.cancel(body.get("key") or "")}
    except Exception:
        return JSONResponse({"ok": False, "error": "取消微信授权失败，请关闭后重试"}, status_code=500)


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
