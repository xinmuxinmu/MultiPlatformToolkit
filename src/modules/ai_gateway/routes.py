from __future__ import annotations

import hmac
from email import policy
from email.parser import BytesParser
from itertools import chain
import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
import anyio

from .base import GatewayError
from .compat import anthropic_events, anthropic_to_openai, collect_completion, completion_to_anthropic
from .connection import build_connection_info
from .core import GATEWAY
from .credential_config import MAX_CREDENTIAL_CONFIG_BYTES, parse_credential_config

MAX_CREDENTIAL_UPLOAD_BYTES = MAX_CREDENTIAL_CONFIG_BYTES + 64 * 1024


def public_error(exc):
    if isinstance(exc, GatewayError):
        return {"message": str(exc), "type": "gateway_error", "code": exc.code}
    return {"message": "平台请求失败，请检查网络和账号状态", "type": "gateway_error", "code": "upstream_error"}


async def error_response(_request, exc):
    return JSONResponse({"error": public_error(exc)}, status_code=exc.status_code)


def local_management(request: Request):
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise GatewayError("账号管理仅允许从本机访问", 403, "local_only")
    hostname = request.url.hostname
    if hostname not in ("127.0.0.1", "::1", "localhost"):
        raise GatewayError("账号管理需要通过本机地址访问", 403, "local_only")
    origin = request.headers.get("origin")
    if origin and (urlsplit(origin).scheme not in ("http", "https") or
                   urlsplit(origin).netloc != request.url.netloc):
        raise GatewayError("拒绝其他网站发起的账号管理请求", 403, "invalid_origin")


def authenticate(request: Request):
    key = request.headers.get("x-api-key", "")
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        key = authorization[7:].strip()
    if not key or not hmac.compare_digest(key, GATEWAY.store.api_key()):
        raise GatewayError("网关 API Key 无效", 401, "invalid_api_key")


router = APIRouter(prefix="/ai-gateway", dependencies=[Depends(local_management)])
proxy_router = APIRouter(prefix="/v1", dependencies=[Depends(authenticate)])


@router.get("/", include_in_schema=False)
def page():
    return FileResponse(Path(__file__).resolve().parents[2] / "web_ui/modules/ai_gateway/ui.html",
                        headers={"Cache-Control": "no-store"})


@router.get("/usage.js", include_in_schema=False)
def usage_script():
    return FileResponse(Path(__file__).resolve().parents[2] / "web_ui/modules/ai_gateway/usage.js",
                        media_type="text/javascript", headers={"Cache-Control": "no-store"})


@router.get("/usage.css", include_in_schema=False)
def usage_styles():
    return FileResponse(Path(__file__).resolve().parents[2] / "web_ui/modules/ai_gateway/usage.css",
                        media_type="text/css", headers={"Cache-Control": "no-store"})


@router.get("/api/usage")
def usage(days: int = Query(7, ge=1, le=90),
          granularity: str = Query("day", pattern="^(day|hour)$"),
          provider: str | None = Query(None, max_length=100),
          model: str | None = Query(None, max_length=500)):
    result = _operation(lambda: GATEWAY.usage.summary(
        days=days, granularity=granularity, provider=provider, model=model))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/api/usage/pricing")
def usage_pricing():
    return JSONResponse(_operation(GATEWAY.usage.pricing), headers={"Cache-Control": "no-store"})


@router.put("/api/usage/pricing")
def update_usage_pricing(body: dict = Body(...)):
    fields = {"input", "output", "cache_read", "cache_creation"}
    if "model" not in body or set(body) - fields - {"model"}:
        raise GatewayError("请指定完整模型 ID 和输入、输出、缓存的参考单价", 400, "invalid_pricing")
    result = _operation(lambda: GATEWAY.usage.set_pricing(
        body["model"], **{field: body.get(field) for field in fields}))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/api/state")
def state(request: Request):
    return {**GATEWAY.state(), "base_url": str(request.base_url).rstrip("/") + "/v1"}


@router.get("/api/key")
def key():
    return JSONResponse({"api_key": GATEWAY.store.api_key()}, headers={"Cache-Control": "no-store"})


@router.post("/api/key/rotate")
def rotate_key():
    return JSONResponse({"api_key": GATEWAY.store.api_key(rotate=True)}, headers={"Cache-Control": "no-store"})


def _operation(call):
    try:
        return call()
    except GatewayError:
        raise
    except Exception:
        raise GatewayError("平台请求失败，请检查网络和账号状态", 502, "upstream_error") from None


@router.post("/api/login/{provider_id}")
def start_login(provider_id: str, body: dict = Body(default={})):
    return _operation(lambda: GATEWAY.start_login(provider_id, body))


@router.get("/api/login/{session_id}")
def poll_login(session_id: str):
    return _operation(lambda: GATEWAY.poll_login(session_id))


@router.delete("/api/login/{session_id}")
def cancel_login(session_id: str):
    GATEWAY.cancel_login(session_id)
    return {"ok": True}


@router.post("/api/import/{provider_id}")
def import_local(provider_id: str):
    return _operation(lambda: GATEWAY.import_local(provider_id))


@router.post("/api/import-local")
def import_all_local():
    return GATEWAY.import_all_local()


@router.post("/api/credentials/{provider_id}")
def import_credential(provider_id: str, body: dict = Body(...)):
    result = _operation(lambda: GATEWAY.import_credential(provider_id, body))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


async def _credential_form(request: Request) -> tuple[bytes, dict[str, str]]:
    content_type = request.headers.get("content-type", "")
    if not content_type.lower().startswith("multipart/form-data;"):
        raise GatewayError("请选择有效的 config.json 文件", 400, "invalid_credential_config")
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_CREDENTIAL_UPLOAD_BYTES:
                raise GatewayError("配置文件不能超过 1 MiB", 413, "credential_config_too_large")
        except ValueError:
            raise GatewayError("上传请求格式无效", 400, "invalid_credential_config") from None

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_CREDENTIAL_UPLOAD_BYTES:
            raise GatewayError("配置文件不能超过 1 MiB", 413, "credential_config_too_large")

    try:
        mime = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") +
            b"\r\nMIME-Version: 1.0\r\n\r\n" + bytes(body))
        if (not mime.is_multipart() or mime.get_content_type() != "multipart/form-data"
                or mime.defects):
            raise ValueError()
        files = []
        fields: dict[str, str] = {}
        for part in mime.iter_parts():
            if part.defects:
                raise ValueError()
            name = part.get_param("name", header="content-disposition")
            if name == "config" and part.get_filename() is not None:
                data = part.get_payload(decode=True)
                if data is None:
                    raise ValueError()
                files.append(data)
            elif name in ("authorization", "user_id") and part.get_filename() is None:
                if name in fields:
                    raise ValueError()
                value = part.get_payload(decode=True)
                if value is None:
                    raise ValueError()
                fields[name] = value.decode(part.get_content_charset() or "utf-8")
            else:
                raise ValueError()
        if len(files) != 1:
            raise ValueError()
    except (LookupError, UnicodeError, ValueError):
        raise GatewayError("上传请求格式无效，请重新选择 config.json", 400,
                           "invalid_credential_config") from None
    if len(files[0]) > MAX_CREDENTIAL_CONFIG_BYTES:
        raise GatewayError("配置文件不能超过 1 MiB", 413, "credential_config_too_large")
    return files[0], fields


@router.post("/api/credentials/{provider_id}/config")
async def import_credential_config(provider_id: str, request: Request):
    raw_config, overrides = await _credential_form(request)
    try:
        body = parse_credential_config(raw_config)
    except ValueError:
        raise GatewayError("配置文件无效，请选择包含授权凭据的 config.json", 400,
                           "invalid_credential_config") from None
    for field in ("authorization", "user_id"):
        value = overrides.get(field, "").strip()
        if value:
            body[field] = value
    result = _operation(lambda: GATEWAY.import_credential(provider_id, body))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.patch("/api/accounts/{account_id}")
def update_account(account_id: str, body: dict = Body(...)):
    return GATEWAY.store.update(account_id, label=body.get("label"), enabled=body.get("enabled"))


@router.delete("/api/accounts/{account_id}")
def delete_account(account_id: str):
    GATEWAY.store.delete(account_id)
    return {"ok": True}


@router.get("/api/models")
def management_models():
    return {"object": "list", "data": _operation(GATEWAY.models)}


@router.get("/api/connection")
def connection(request: Request):
    def build():
        catalog = GATEWAY.models()
        state = GATEWAY.state()
        return build_connection_info(str(request.base_url).rstrip("/") + "/v1",
                                     state["providers"], state["accounts"], catalog)

    return JSONResponse(_operation(build), headers={"Cache-Control": "no-store"})


@proxy_router.get("/models")
def models():
    return {"object": "list", "data": _operation(GATEWAY.models)}


def _primed(payload, account_id):
    chunks = GATEWAY.chat(payload, account_id)
    try:
        first = _operation(lambda: next(chunks))
    except Exception:
        chunks.close()
        raise
    return chunks, chain([first], chunks)


def _parameter_headers(payload):
    model = payload.get("model")
    if not isinstance(model, str) or "/" not in model:
        return {}
    provider = GATEWAY.providers.get(model.split("/", 1)[0])
    ignored_parameters = getattr(provider, "ignored_parameters", None)
    names = ignored_parameters(payload) if callable(ignored_parameters) else []
    return {"X-AI-Gateway-Ignored-Parameters": ", ".join(names)} if names else {}


def _sse(chunks, *, anthropic=False, owner=None):
    try:
        for value in chunks:
            if anthropic:
                event, data = value
                yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            else:
                yield "data: " + json.dumps(value, ensure_ascii=False) + "\n\n"
        if not anthropic:
            yield "data: [DONE]\n\n"
    except Exception as exc:
        data = {"error": public_error(exc)}
        if anthropic:
            yield "event: error\ndata: " + json.dumps({"type": "error", **data}, ensure_ascii=False) + "\n\n"
        else:
            yield "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
    finally:
        close = getattr(owner if owner is not None else chunks, "close", None)
        if close:
            close()


class OwnedStream(StreamingResponse):
    def __init__(self, *args, owner, **kwargs):
        self.owner = owner
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(self.owner.close)


@proxy_router.post("/chat/completions")
def chat(request: Request, body: dict = Body(...)):
    if body.get("n", 1) != 1:
        raise GatewayError("当前仅支持 n=1", 400, "unsupported_parameter")
    parameter_headers = _parameter_headers(body)
    chunks, primed = _primed(body, request.headers.get("x-ai-account"))
    if body.get("stream"):
        return OwnedStream(_sse(primed, owner=chunks), owner=chunks, media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                                          **parameter_headers},
                                 background=BackgroundTask(chunks.close))
    try:
        result = _operation(lambda: collect_completion(primed, body["model"]))
        return JSONResponse(result, headers=parameter_headers) if parameter_headers else result
    finally:
        chunks.close()


@proxy_router.post("/messages")
def messages(request: Request, body: dict = Body(...)):
    model = body.get("model")
    if isinstance(model, str) and "/" in model:
        provider = GATEWAY.provider(model.split("/", 1)[0], "chat")
        formats = provider.capabilities.get("api_formats")
        if isinstance(formats, list) and "anthropic-messages" not in formats:
            raise GatewayError("该平台暂不支持 Anthropic Messages，请使用 OpenAI Chat Completions",
                               400, "unsupported_format")
    try:
        payload = anthropic_to_openai(body)
    except (KeyError, TypeError, AttributeError):
        raise GatewayError("Anthropic 消息或工具参数格式无效", 400, "invalid_request") from None
    chunks, primed = _primed(payload, request.headers.get("x-ai-account"))
    if body.get("stream"):
        return OwnedStream(_sse(anthropic_events(primed, body["model"]), anthropic=True, owner=chunks), owner=chunks,
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                                 background=BackgroundTask(chunks.close))
    try:
        return _operation(lambda: completion_to_anthropic(collect_completion(primed, body["model"])))
    finally:
        chunks.close()
