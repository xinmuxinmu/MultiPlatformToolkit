"""抖音共享账号库的本机 HTTP 接口。

聊天记录导出模块移除后，抖音粉丝团页面的「扫码登录」仍通过这里完成：
密码解锁（沿用旧 panel_config.json 的 password_hash）与浏览器扫码登录，
登录成功后账号写入 data/douyin_chat/accounts/，火花续期与粉丝团共用。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import accounts as _accts
from . import paths

router = APIRouter(prefix="/douyin-accounts")

# ── Auth（复用旧面板的本机管理密码；未设置密码时直接放行）──
_active_tokens: dict[str, float] = {}
_TOKEN_TTL = 7 * 24 * 3600


def _get_password_hash() -> str | None:
    try:
        with open(paths.CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f).get("password_hash") or None
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None


def _hash_password(pw: str) -> str:
    return hashlib.sha256(pw.encode()).hexdigest()


def _verify_token(token: str) -> bool:
    if not token:
        return False
    exp = _active_tokens.get(token)
    if exp and time.time() < exp:
        return True
    _active_tokens.pop(token, None)
    return False


class AuthLoginRequest(BaseModel):
    password: str


@router.get("/api/auth/check")
def auth_check(request: Request):
    """Check if password is set and if current token is valid."""
    pw_hash = _get_password_hash()
    if not pw_hash:
        return {"need_password": False, "authenticated": True}
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not token:
        token = request.query_params.get("token", "")
    return {"need_password": True, "authenticated": _verify_token(token)}


@router.post("/api/auth/login")
def auth_login(req: AuthLoginRequest):
    pw_hash = _get_password_hash()
    if not pw_hash:
        return JSONResponse({"error": "no password set"}, status_code=400)
    if not hmac.compare_digest(_hash_password(req.password), pw_hash):
        raise HTTPException(403, "密码错误")
    token = secrets.token_urlsafe(32)
    _active_tokens[token] = time.time() + _TOKEN_TTL
    return {"token": token}


# ── 浏览器扫码登录 ──
_browser_login_state = {
    "status": "idle",  # idle | starting | waiting_scan | finalizing | done | failed | cancelled
    "message": "",
    "account": None,
    "_context": None,
    "_pw": None,
}


def _in_docker() -> bool:
    return os.path.exists("/.dockerenv") or bool(os.environ.get("DOUYIN_IN_DOCKER"))


async def _browser_login_cleanup():
    try:
        if _browser_login_state["_context"]:
            await _browser_login_state["_context"].close()
    except Exception:
        pass
    try:
        if _browser_login_state["_pw"]:
            await _browser_login_state["_pw"].stop()
    except Exception:
        pass
    _browser_login_state["_context"] = None
    _browser_login_state["_pw"] = None


async def _browser_login_flow():
    """Headful QR login staged in .pending, finalized into an account."""
    from modules.signin.core import find_browser

    browser = find_browser()
    if not browser:
        _browser_login_state["status"] = "failed"
        _browser_login_state["message"] = (
            "登录失败：没找到 Chrome 或 Edge，请先安装系统浏览器后再扫码登录。")
        _accts.clear_pending()
        return

    from playwright.async_api import async_playwright

    _accts.clear_pending()
    os.makedirs(_accts.pending_profile_dir(), exist_ok=True)
    ctx = None
    try:
        pw = await async_playwright().start()
        _browser_login_state["_pw"] = pw
        ctx = await pw.chromium.launch_persistent_context(
            _accts.pending_profile_dir(),
            executable_path=browser,
            headless=False,
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
            args=["--disable-blink-features=AutomationControlled"],
        )
        _browser_login_state["_context"] = ctx
        await ctx.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            await page.goto("https://www.douyin.com/", wait_until="commit", timeout=60000)
        except Exception:
            pass

        _browser_login_state["status"] = "waiting_scan"
        _browser_login_state["message"] = "请在弹出的浏览器窗口中扫码登录（5 分钟内有效）"
        logged_in = False
        for _ in range(300):
            if _browser_login_state["status"] != "waiting_scan":
                break  # cancelled
            try:
                cookies = await ctx.cookies("https://www.douyin.com")
            except Exception:
                await asyncio.sleep(1)
                continue
            if any(c.get("name") == "sessionid" and c.get("value") for c in cookies):
                logged_in = True
                break
            await asyncio.sleep(1)

        if not logged_in:
            if _browser_login_state["status"] == "waiting_scan":
                _browser_login_state["status"] = "failed"
                _browser_login_state["message"] = "登录超时（5 分钟）"
            return

        # Logged in: flush cookies to disk, grab identity, finalize.
        _browser_login_state["status"] = "finalizing"
        _browser_login_state["message"] = "登录成功，正在保存账号..."
        await asyncio.sleep(4)
        info = await _accts.fetch_self_info(page)
        try:
            cookies = await ctx.cookies()
        except Exception:
            cookies = []
        await ctx.close()
        _browser_login_state["_context"] = None
        ctx = None

        account = _accts.finalize_account_from_pending(
            info=info, cookies=cookies, source="qr")
        _accts.clear_pending()
        _browser_login_state["status"] = "done"
        _browser_login_state["message"] = "已添加账号：" + _accts.display_name(account)
        _browser_login_state["account"] = account
    except Exception as e:
        _browser_login_state["status"] = "failed"
        _browser_login_state["message"] = f"登录错误: {e}"
    finally:
        if ctx is not None:
            try:
                await ctx.close()
            except Exception:
                pass
        await _browser_login_cleanup()
        _accts.clear_pending()


@router.post("/api/browser-login/start")
async def browser_login_start():
    """Pop up a real browser window on the host for QR login."""
    if _browser_login_state["status"] in ("starting", "waiting_scan", "finalizing"):
        return JSONResponse({"error": "登录流程已在进行中"}, status_code=409)
    if _in_docker():
        return JSONResponse({"error": "Docker 环境无法弹出浏览器"}, status_code=400)
    _browser_login_state["status"] = "starting"
    _browser_login_state["message"] = "正在启动浏览器..."
    _browser_login_state["account"] = None
    asyncio.create_task(_browser_login_flow())
    return {"status": "started"}


@router.get("/api/browser-login/status")
async def browser_login_status():
    return {
        "status": _browser_login_state["status"],
        "message": _browser_login_state["message"],
        "account": _browser_login_state["account"],
    }


@router.post("/api/browser-login/cancel")
async def browser_login_cancel():
    if _browser_login_state["status"] not in ("starting", "waiting_scan", "finalizing"):
        return {"status": "idle"}
    _browser_login_state["status"] = "cancelled"
    _browser_login_state["message"] = "已取消"
    for _ in range(50):
        if _browser_login_state["status"] != "cancelled":
            break
        await asyncio.sleep(0.1)
    return {"status": "cancelled"}


async def shutdown_background_tasks():
    """Close the login browser when the app exits."""
    if _browser_login_state["status"] in ("starting", "waiting_scan", "finalizing"):
        _browser_login_state["status"] = "cancelled"
    await _browser_login_cleanup()