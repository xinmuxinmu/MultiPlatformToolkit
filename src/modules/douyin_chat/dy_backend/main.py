"""FastAPI backend for browsing exported Douyin chat data."""
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from typing import Literal

from fastapi import FastAPI, Query, Request, HTTPException
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from starlette.routing import get_route_path

from . import database
from dy_common import config, paths

app = FastAPI(title="抖音聊天记录浏览器", version="1.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Auth system ──
_active_tokens: dict[str, float] = {}  # token -> expire_timestamp
_TOKEN_TTL = 7 * 24 * 3600  # 7 days


def _get_password_hash() -> str | None:
    """Read password hash from config."""
    return config.get_password_hash()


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


def _verify_api_token(token: str, path: str, method: str) -> bool:
    """持久 API token 只授权只读端点：GET /api/*（面板与删除操作除外）。"""
    if not token or method != "GET" or not path.startswith("/api/"):
        return False
    api_token = config.get_api_token()
    return bool(api_token) and hmac.compare_digest(token, api_token)


def _mark_message_directions(items, me_uid: str):
    """Add left/right direction when stored sender and active UID are known."""
    owner = str(me_uid or "").strip()
    marked = []
    for item in items or []:
        row = dict(item)
        sender = str(row.get("sender_uid") or "").strip()
        if owner and sender:
            row["direction"] = "outgoing" if sender == owner else "incoming"
        marked.append(row)
    return marked


def _active_message_directions(items):
    from dy_common import accounts
    active = accounts.get_active() or {}
    return _mark_message_directions(items, active.get("uid") or "")


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    # 挂载到统一应用时 scope["path"] 仍含 /douyin-chat 前缀，get_route_path
    # 会按 root_path 剥出子应用内路径；鉴权规则必须基于后者。
    path = get_route_path(request.scope)
    # Public paths: auth endpoints, static assets, favicon
    if (path.startswith("/api/auth/") or
        path.startswith("/assets") or
        path.startswith("/media") or
        path == "/favicon.svg"):
        return await call_next(request)
    # Protected paths: /api/* and /panel*
    needs_auth = path.startswith("/api/") or path.startswith("/panel")
    if not needs_auth:
        return await call_next(request)
    # If no password set, allow all
    if not _get_password_hash():
        return await call_next(request)
    # Panel HTML page itself is allowed (login screen is embedded)
    if path in ("/panel", "/panel/"):
        return await call_next(request)
    # Check token from header, query param, or cookie
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not token:
        token = request.query_params.get("token", "")
    if not token:
        token = request.cookies.get("auth_token", "")
    if _verify_token(token):
        return await call_next(request)
    if _verify_api_token(token, path, request.method):
        return await call_next(request)
    return JSONResponse({"error": "unauthorized"}, status_code=401)


@app.middleware("http")
async def utf8_response_middleware(request: Request, call_next):
    """让浏览器显式按 UTF-8 解码（Windows 部署下尤其重要）。"""
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    if (
        content_type.startswith(("application/json", "text/html"))
        and "charset=" not in content_type.lower()
    ):
        response.headers["content-type"] = f"{content_type}; charset=utf-8"
    return response


from pydantic import BaseModel


class AuthLoginRequest(BaseModel):
    password: str


@app.get("/api/auth/check")
def auth_check(request: Request):
    """Check if password is set and if current token is valid."""
    pw_hash = _get_password_hash()
    if not pw_hash:
        return {"need_password": False, "authenticated": True}
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not token:
        token = request.query_params.get("token", "")
    return {"need_password": True, "authenticated": _verify_token(token)}


@app.post("/api/auth/login")
def auth_login(req: AuthLoginRequest):
    pw_hash = _get_password_hash()
    if not pw_hash:
        # Previously `return {...}, 400`, which FastAPI serialized as HTTP 200
        # with a JSON array body. Return a real 400.
        return JSONResponse({"error": "no password set"}, status_code=400)
    if not hmac.compare_digest(_hash_password(req.password), pw_hash):
        raise HTTPException(403, "密码错误")
    token = secrets.token_urlsafe(32)
    _active_tokens[token] = time.time() + _TOKEN_TTL
    return {"token": token}

# Serve the active account's media. Resolved per request because switching
# accounts changes the media root.
@app.get("/media/{file_path:path}")
def serve_media(file_path: str):
    root = os.path.realpath(paths.MEDIA_DIR)
    target = os.path.realpath(os.path.join(root, file_path))
    if target != root and not target.startswith(root + os.sep):
        raise HTTPException(404)
    if not os.path.isfile(target):
        raise HTTPException(404)
    return FileResponse(target)


@app.get("/api/stats")
def stats():
    return database.get_stats()


@app.get("/api/conversations")
def list_conversations(
    search: str = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    items, total = database.get_conversations(search=search, page=page, page_size=page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@app.get("/api/conversations/{conv_id}")
def get_conversation(conv_id: str):
    conv = database.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "会话不存在")
    return conv


def _do_delete_conversation(conv_id: str):
    conv = database.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "会话不存在")
    return database.delete_conversation(conv_id)


@app.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: str):
    return _do_delete_conversation(conv_id)


# POST alias for proxies that block DELETE method
@app.post("/api/conversations/{conv_id}/delete")
def delete_conversation_post(conv_id: str):
    return _do_delete_conversation(conv_id)


@app.get("/api/conversations/{conv_id}/messages")
def list_messages(
    conv_id: str,
    page_size: int = Query(100, ge=1, le=500),
    before_seq: int = Query(None),
    after_seq: int = Query(None),
):
    conv = database.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "会话不存在")
    items, total = database.get_messages(conv_id, page_size=page_size, before_seq=before_seq, after_seq=after_seq)
    items = _active_message_directions(items)
    return {"items": items, "total": total, **database.get_message_page_bounds(conv_id, items)}


@app.get("/api/conversations/{conv_id}/messages/by-date")
def list_messages_by_date(
    conv_id: str,
    date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    tz: float = Query(8, ge=-12, le=14),
    limit: int = Query(5000, ge=1, le=5000),
):
    conv = database.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "会话不存在")
    items = database.get_messages_by_date(conv_id, date, tz_hours=tz, limit=limit)
    return {"items": _active_message_directions(items), "total": len(items), "date": date}


@app.get("/api/conversations/{conv_id}/messages/range")
def list_messages_range(
    conv_id: str,
    start_seq: int = Query(..., ge=0),
    end_seq: int = Query(..., ge=0),
):
    if end_seq < start_seq:
        raise HTTPException(400, "end_seq 不能小于 start_seq")
    conv = database.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "会话不存在")
    items = database.get_messages_range(conv_id, start_seq, end_seq)
    return {"items": _active_message_directions(items), "total": len(items)}


@app.get("/api/conversations/{conv_id}/stats/daily")
def daily_stats(conv_id: str, tz: float = Query(8, ge=-12, le=14)):
    conv = database.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "会话不存在")
    return {"items": database.get_daily_stats(conv_id, tz_hours=tz)}


@app.get("/api/token")
def get_api_token():
    """查看持久 API token（受与其余 /api/ 相同的鉴权保护）。"""
    return {"token": config.ensure_api_token()}


@app.get("/api/conversations/{conv_id}/senders")
def list_senders(conv_id: str):
    conv = database.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "会话不存在")
    return database.get_senders(conv_id)


@app.get("/api/search")
def search(
    q: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    conv_id: str | None = Query(None),
    start_time: int | None = Query(None, ge=0),
    end_time: int | None = Query(None, ge=0),
    media_type: Literal["image", "video", "media"] | None = Query(None),
):
    if start_time is not None and end_time is not None and start_time >= end_time:
        raise HTTPException(422, "结束时间必须晚于开始时间")
    if not q.strip() and not conv_id and start_time is None and end_time is None and not media_type:
        raise HTTPException(422, "请指定搜索条件")
    items, total = database.search_messages(
        q.strip(), page=page, page_size=page_size, conv_id=conv_id,
        start_time=start_time, end_time=end_time, media_type=media_type,
    )
    return {"items": _active_message_directions(items), "total": total, "page": page, "page_size": page_size}


@app.get("/api/messages/{msg_id}")
def get_message(msg_id: str):
    msg = database.get_message(msg_id)
    if not msg:
        raise HTTPException(404, "消息不存在")
    return _active_message_directions([msg])[0]


@app.get("/api/messages/{msg_id}/forward")
def get_forward_messages(msg_id: str):
    from .forwarded import resolve_forward

    msg = database.get_message(msg_id)
    if not msg:
        raise HTTPException(404, "消息不存在")
    conn = database.get_db()
    try:
        result = resolve_forward(msg, conn)
    finally:
        conn.close()
    if result is None:
        raise HTTPException(422, "这不是合并转发消息")
    return result


@app.get("/api/messages/{msg_id}/referenced-video")
def get_referenced_video(msg_id: str):
    message = database.find_referenced_video(msg_id)
    if not message:
        raise HTTPException(404, "引用的消息未归档")
    return message


@app.get("/api/users")
def list_users():
    return database.get_all_users()


@app.get("/api/users/{uid}")
def get_user(uid: str):
    user = database.get_user(uid)
    if not user:
        raise HTTPException(404, "用户不存在")
    return user


def _spark_account_id() -> str:
    from dy_common import accounts
    active = accounts.get_active()
    return active["id"] if active else ""


@app.get("/api/ui/settings")
def ui_settings():
    """统一入口的全局外观设置（主题/语言/无头模式）。"""
    from app.ui_settings import load_settings
    return load_settings()


@app.get("/api/spark/map")
def spark_map():
    """会话列表用：当前账号的火花天数 + 定时任务时间。"""
    from dy_common.spark_bridge import (
        load_spark_fire_days, load_spark_friends, load_spark_tasks,
    )
    account_id = _spark_account_id()
    return {
        "fire": load_spark_fire_days(account_id),
        "tasks": load_spark_tasks(account_id),
        "sec_uids": load_spark_friends(),
    }


@app.get("/api/spark/info")
def spark_info(name: str):
    """右侧火花详情：天数、任务、今日是否已续、最近发送。"""
    from dy_common.spark_bridge import spark_info_for
    return spark_info_for(name, _spark_account_id())


class LocalMessageRequest(BaseModel):
    text: str


@app.post("/api/conversations/{conv_id}/messages/local")
def save_local_message(conv_id: str, req: LocalMessageRequest):
    """把从查看器直接发出的消息备份到本地数据库。"""
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "消息内容为空")
    from dy_common import accounts
    from dy_common.db import update_conversation_stats

    conn = database.get_db()
    try:
        conv = conn.execute(
            "SELECT name FROM conversations WHERE conv_id = ?", (conv_id,)
        ).fetchone()
        if not conv:
            raise HTTPException(404, "会话不存在")
        active = accounts.get_active() or {}
        sender_uid = str(active.get("uid") or "")
        sender_name = str(active.get("name") or "我")
        seq = int(conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE conv_id = ?",
            (conv_id,),
        ).fetchone()[0] or 1)
        msg_id = "local-" + uuid.uuid4().hex
        ts = int(time.time())
        raw = json.dumps({"_local_backup": True, "text": text}, ensure_ascii=False)
        conn.execute(
            """INSERT INTO messages
               (msg_id, conv_id, sender_uid, sender_name, content, msg_type,
                media_url, media_local_path, timestamp, seq, raw_data, ref_msg)
               VALUES (?, ?, ?, ?, ?, 1, '', '', ?, ?, ?, NULL)""",
            (msg_id, conv_id, sender_uid, sender_name, text, ts, seq, raw),
        )
        update_conversation_stats(conn, conv_id)
        conn.commit()
        return {
            "ok": True,
            "msg_id": msg_id,
            "seq": seq,
            "sender_uid": sender_uid,
            "sender_name": sender_name,
            "timestamp": ts,
        }
    finally:
        conn.close()


# Control panel
from dy_backend.control_panel import control_router, restore_schedule_on_startup
app.include_router(control_router)

# Screenshot rendering (headless chromium against our own frontend)
from dy_backend.screenshot import screenshot_router
app.include_router(screenshot_router)

# ChatLab 远程数据源协议（Pull 模式）：ChatLab 定时来拉增量消息
from dy_backend.chatlab_pull import chatlab_router
app.include_router(chatlab_router)


@app.on_event("startup")
async def startup():
    from dy_common.db import init_db
    from dy_common import accounts
    from dy_common.storage import ensure_data_migrated
    accounts.ensure_migrated()
    accounts.normalize_account_ids()
    ensure_data_migrated()
    init_db()
    config.ensure_api_token()
    await restore_schedule_on_startup()


@app.on_event("shutdown")
async def shutdown():
    from dy_backend.control_panel import shutdown_background_tasks
    await shutdown_background_tasks()

# Serve Vue frontend (must be last)
_frontend_dist = paths.FRONTEND_DIST
if os.path.isdir(_frontend_dist):
    app.mount("/assets", StaticFiles(directory=os.path.join(_frontend_dist, "assets")), name="assets")

    _index_html = os.path.join(_frontend_dist, "index.html")
    # 前端重新构建后资源文件名会变，入口 HTML 必须每次回源，避免浏览器继续吃旧页面
    _NO_STORE = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    @app.get("/favicon.svg")
    def serve_favicon():
        return FileResponse(os.path.join(_frontend_dist, "favicon.svg"), media_type="image/svg+xml")

    @app.get("/")
    def serve_frontend_root():
        return FileResponse(_index_html, headers=_NO_STORE)

    @app.get("/{full_path:path}")
    def serve_frontend(full_path: str):
        if full_path.startswith("panel"):
            raise HTTPException(404)
        return FileResponse(_index_html, headers=_NO_STORE)
