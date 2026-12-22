"""Doubao desktop text chat, verified against the installed client on 2026-12-01."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Iterator

import httpx

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.client_compat import ignored_parameters, validate_client_options
from modules.ai_checkin.vendor import doubao_checkin as protocol

ORIGIN = "https://www.doubao.com"
CHAT_PATH = "/samantha/chat/completion"
MODEL_CHAT_PATH = "/chat/completion"
MODEL_CATALOG_PATH = "/alice/slot/action_bar_v3/brief_list"
DEFAULT_BOT_ID = "7338286299411103781"
MODEL_ID = "doubao"
MODEL_CACHE_SECONDS = 300


def _read_desktop_context() -> dict:
    # Read only the native device field. Browser scoped IDs and analytics web IDs
    # are different identities and must never be substituted here.
    roots = (protocol._windows_client_roots() if protocol.sys.platform == "win32"
             else [protocol.CLIENT_DATA_DIR] if protocol.sys.platform == "darwin" else [])
    devices = set()
    for root in roots:
        try:
            state = json.loads((Path(root) / "Local State").read_text(encoding="utf-8"))
            device = state["aha"]["device"]["device_id"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if _device_id(device):
            devices.add(device)
    return {"device_id": next(iter(devices))} if len(devices) == 1 else {}


def _device_id(value) -> bool:
    return isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 64


def _desktop_params(credential) -> dict:
    device = credential.get("device_id")
    if not _device_id(device):
        raise GatewayError("豆包桌面设备信息缺失，请重新导入本机豆包账号",
                           401, "desktop_context_missing")
    params = protocol._doubao_common_params(credential["cookies"])
    params.update(device_id=device, fp="verify_" + device)
    return params


def _token(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not any(c in value for c in "\r\n")


def _cookie_header(cookies) -> str:
    value = protocol._cookie_header(cookies)
    if not _token(value):
        raise GatewayError("豆包本机登录态无效，请先在豆包电脑版登录", 401, "login_required")
    return value


def _headers(credential, accept="text/event-stream") -> dict:
    return {
        "User-Agent": protocol.CLIENT_UA, "Accept": accept,
        "Content-Type": "application/json", "Origin": ORIGIN,
        "Referer": ORIGIN + "/chat/", "Cookie": credential["cookies"],
        "Agw-Js-Conv": "str",
    }


def _catalog_key(value) -> str:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        key = str(value).strip()
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", key):
            return key
    return ""


def _model_key(item) -> str:
    if not isinstance(item, dict):
        return ""
    key = item.get("model_item_key")
    if key is not None and key != "":
        return _catalog_key(key)
    return _catalog_key(item.get("item_id"))


def _items(section) -> list:
    values = section.get("item_list") if isinstance(section, dict) else None
    return values if isinstance(values, list) else []


def _catalog_models(response) -> list[dict]:
    """Read the desktop selector, excluding task modes and thinking levels."""
    if not isinstance(response, dict) or str(response.get("code")) != "0":
        raise GatewayError("豆包模型目录请求失败，请检查本机登录状态", 502, "models_unavailable")
    data = response.get("data")
    entries = data.get("entry_list") if isinstance(data, dict) else None
    entries = entries if isinstance(entries, list) else []
    switch = next((item.get("active_switch_conf") for item in entries
                   if isinstance(item, dict) and item.get("action_bar_key") == "coco_deep_thinking"
                   and isinstance(item.get("active_switch_conf"), dict)), None)
    if switch is None:
        raise GatewayError("豆包未返回有效模型目录", 502, "invalid_response")
    selections = []
    config = switch.get("menu_conf_v2") if switch.get("use_menu_conf_v2") else None
    if isinstance(config, dict):
        for mode in _items(config.get("mode_list")):
            if not isinstance(mode, dict) or mode.get("agent_mode") != 1:
                continue
            mode_id = _catalog_key(mode.get("mode_id"))
            if not mode_id:
                continue
            section = mode.get("model_list") if config.get("use_mode_model_list") else None
            if not isinstance(section, dict):
                section = config.get("model_list")
            supported = mode.get("support_models")
            supported = {_model_key(item) for item in supported} if isinstance(supported, list) else None
            for item in _items(section):
                if supported is not None and _model_key(item) not in supported:
                    continue
                selections.append((mode_id, item))
    else:
        # Older clients expose the same routing fields on the legacy menu.
        selections = [(_catalog_key(item.get("default_mode")), item)
                      for item in _items(switch.get("menu_conf"))
                      if isinstance(item, dict) and item.get("agent_mode") == 1]
    result = {}
    for mode_id, item in selections:
        key = _model_key(item)
        if not key or not mode_id or key == MODEL_ID or not isinstance(item, dict):
            continue
        name = item.get("name")
        item_id = item.get("item_id")
        if (not isinstance(name, str) or not name.strip() or len(name) > 200
                or any(ord(char) < 32 for char in name)
                or isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 0):
            continue
        extra = item.get("model_extra_params")
        extra = extra if isinstance(extra, dict) else {}
        if len(json.dumps(extra, ensure_ascii=False)) > 65536:
            continue
        reasoning = item.get("reasoning_effort_config")
        reasoning = reasoning if isinstance(reasoning, dict) else {}
        options = reasoning.get("option_list")
        options = options if isinstance(options, list) else []
        levels = {entry.get("level") for entry in options
                  if isinstance(entry, dict) and isinstance(entry.get("level"), int)
                  and not isinstance(entry.get("level"), bool) and 1 <= entry["level"] <= 8}
        default = reasoning.get("default_level")
        subscription = item.get("subscribe_config")
        needs_upgrade = isinstance(subscription, dict) and subscription.get("need_upgrade") is True
        selection = {"id": key, "name": name.strip(), "mode_id": mode_id,
                     "item_id": item_id, "model_extra_params": extra,
                     "subscription_required": needs_upgrade}
        if isinstance(default, int) and not isinstance(default, bool) and default in levels:
            selection["reasoning_effort"] = default
        # A model may occur in more than one chat mode; use its advertised
        # default mode instead of inventing extra model aliases per mode.
        if key not in result or mode_id == _catalog_key(item.get("default_mode")):
            result[key] = selection
    if not result:
        raise GatewayError("豆包模型目录中没有可用的文本对话模型", 502, "models_unavailable")
    return list(result.values())


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for block in value:
            if not isinstance(block, dict) or block.get("type") != "text":
                raise GatewayError("豆包当前仅支持文本消息", 400, "unsupported_content")
            if not isinstance(block.get("text"), str):
                raise GatewayError("豆包文本块的 text 必须是字符串", 400, "unsupported_content")
            parts.append(block["text"])
        return "\n".join(parts)
    if value is None:
        return ""
    raise GatewayError("豆包当前仅支持文本消息", 400, "unsupported_content")


def _message_text(message: dict) -> str:
    if message.get("tool_calls") or message.get("function_call"):
        raise GatewayError("豆包当前不支持工具调用消息", 400, "unsupported_content")
    role = message.get("role")
    if role not in ("system", "user", "assistant"):
        raise GatewayError("豆包当前仅支持 system、user、assistant 消息", 400, "unsupported_content")
    text = _text(message.get("content"))
    if role == "system":
        return "[system]\n" + text
    if role == "assistant":
        return "[assistant]\n" + text
    return text


def _prompt(payload: dict) -> str:
    validate_client_options(payload, "豆包", {"model", "messages", "stream"})
    model = payload.get("model", MODEL_ID)
    if not isinstance(model, str) or not _catalog_key(model) or model != model.strip():
        raise GatewayError("豆包模型不存在，请从模型目录复制完整 ID", 404, "model_not_found")
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        raise GatewayError("messages 必须是非空数组", 400, "invalid_messages")
    texts = [_message_text(item) for item in messages if isinstance(item, dict)]
    if len(texts) != len(messages) or not any(texts):
        raise GatewayError("豆包当前仅支持文本消息", 400, "unsupported_content")
    return "\n\n".join(text for text in texts if text)


def _model_payload(text: str, selection: dict) -> dict:
    """The desktop IM route carries model selection in option.model_config."""
    key, mode = selection["id"], selection["mode_id"]
    effort = selection.get("reasoning_effort")
    initial = {"mode_id": mode, "model_item_key": key}
    aggregate = {**initial, "agent_mode": "1"}
    config = {"model_item_key": key, "model_extra_params": selection["model_extra_params"]}
    if effort is not None:
        initial["reasoning_effort"] = aggregate["reasoning_effort"] = str(effort)
        config["reasoning_effort"] = effort
    now = time.time()
    return {
        "client_meta": {
            "local_conversation_id": "local_" + str(uuid.uuid4().int % 10**18),
            "conversation_id": "", "bot_id": DEFAULT_BOT_ID,
            "last_section_id": "", "last_message_index": 0, "local_permissions": [],
        },
        "messages": [{
            "local_message_id": str(uuid.uuid4()), "message_status": 0,
            "content_block": [{"block_id": str(uuid.uuid4()), "block_type": 10000,
                               "content": {"text_block": {"text": text}}}],
        }],
        "option": {
            "send_message_scene": "", "create_time_ms": int(now * 1000),
            "is_audio": False, "answer_with_suggest": False, "agent_mode": 1,
            "tts_switch": False, "need_deep_think": selection["item_id"],
            "click_clear_context": False, "is_regen": False, "is_replace": False,
            "disable_sse_cache": False, "scene_type": 0, "unique_key": str(uuid.uuid4()),
            "start_seq": 0, "need_create_conversation": True,
            "conversation_init_ext": initial, "regen_query_id": [], "edit_query_id": [],
            "message_from": 0, "sse_recv_event_options": {"support_chunk_delta": True},
            "support_lazy_fetch_stream": False,
            "recovery_option": {"is_recovery": False, "req_create_time_sec": int(now),
                                "append_sse_event_scene": 0},
            "message_storage_type": 0, "model_config": config, "aggregate_params": aggregate,
        },
        "ext": {},
    }


def _sse(response):
    event, data, size = "", [], 0
    for line in response.iter_lines():
        if line is None:
            continue
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            value = line[5:].lstrip(" ")
            size += len(value)
            if size > 4 * 1024 * 1024:
                raise GatewayError("豆包返回的流事件过大", 502, "invalid_stream")
            data.append(value)
        elif not line:
            if data:
                yield event, "\n".join(data)
            event, data, size = "", [], 0
    if data:
        yield event, "\n".join(data)


def _event(raw):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, UnicodeError):
        raise GatewayError("豆包返回非 JSON 流事件", 502, "invalid_stream") from None
    if not isinstance(value, dict):
        raise GatewayError("豆包流事件格式无效", 502, "invalid_stream")
    if value.get("error"):
        raise GatewayError("豆包模型服务返回错误", 502, "upstream_error")
    return value


def _content_from_event(value):
    payload = value.get("event_data")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            raise GatewayError("豆包流事件格式无效", 502, "invalid_stream") from None
    if not isinstance(payload, dict):
        return None
    message = payload.get("message")
    if isinstance(message, dict):
        payload = message
    content = payload.get("content_obj")
    if isinstance(content, dict):
        if "text" not in content:
            return None
        text = content["text"]
        if not isinstance(text, str):
            raise GatewayError("豆包文本响应格式无效", 502, "invalid_stream")
        return text
    content = payload.get("content")
    if isinstance(content, str):
        try:
            decoded = json.loads(content)
        except (ValueError, TypeError):
            raise GatewayError("豆包文本响应格式无效", 502, "invalid_stream") from None
        if not isinstance(decoded, dict) or ("text" in decoded and not isinstance(decoded["text"], str)):
            raise GatewayError("豆包文本响应格式无效", 502, "invalid_stream")
        return decoded.get("text")
    return None


def _upstream_error(value):
    # Do not relay arbitrary upstream messages, which can contain request data.
    detail = value.get("error_detail")
    detail = detail if isinstance(detail, dict) else {}
    code = str(detail.get("code") or value.get("error_code") or value.get("code") or "")
    if code == "710022002":
        raise GatewayError("豆包请求过于频繁，请稍后重试（710022002）", 429, "rate_limited")
    if code == "710020202":
        raise GatewayError("豆包拒绝了聊天请求参数（710020202）", 502, "invalid_upstream_request")
    raise GatewayError("豆包模型服务返回错误", 502, "upstream_error")


def _block_text(block):
    content = block.get("content")
    if not isinstance(content, dict):
        return ""
    text = content.get("text_block")
    if isinstance(text, dict) and isinstance(text.get("text"), str):
        return text["text"]
    code = content.get("code_block")
    if isinstance(code, dict) and isinstance(code.get("code"), str):
        return code["code"]
    return ""


def _patch_blocks(blocks, operation):
    """Apply the official content-block append/replace/delete semantics."""
    if operation.get("patch_object") != 1:
        return
    value = operation.get("patch_value") or {}
    if not isinstance(value, dict):
        raise GatewayError("豆包流事件格式无效", 502, "invalid_stream")
    incoming = value.get("content_block") or []
    if not isinstance(incoming, list):
        raise GatewayError("豆包流事件格式无效", 502, "invalid_stream")
    patch_type = operation.get("patch_type")
    if patch_type in (2, 3):
        blocks.clear()
    if patch_type == 3:
        return
    for block in incoming:
        if not isinstance(block, dict):
            raise GatewayError("豆包流事件格式无效", 502, "invalid_stream")
        key = str(block.get("block_id") or "")
        if not key:
            continue
        kind = block.get("patch_type") if patch_type == 1 else 2
        if kind == 3:
            blocks.pop(key, None)
        elif kind == 2:
            blocks[key] = _block_text(block)
        elif kind == 1:
            blocks[key] = blocks.get(key, "") + _block_text(block)


class DoubaoProvider:
    id = "doubao"
    name = "豆包"
    ignored_parameters = staticmethod(ignored_parameters)
    capabilities = dict(login=False, local_import=True, chat=True, checkin=True,
                        tools_supported=False, api_formats=["openai-chat-completions"],
                        thinking_supported=False)

    def __init__(self, client_factory=None):
        self._client_factory = client_factory or httpx.Client
        self._model_cache = {}
        self._model_lock = threading.Lock()

    def import_local(self) -> list[dict]:
        try:
            profiles, _ = protocol.read_client_profiles()
        except GatewayError:
            raise
        except Exception as exc:
            raise GatewayError("豆包本机登录态不可读取，请在豆包电脑版登录后重试", 401, "local_import_failed") from exc
        context = _read_desktop_context()
        accounts = []
        for profile, cookies in profiles:
            cookie = _cookie_header(cookies)
            if not cookie:
                continue
            # Keep account identity stable without exposing cookie values.
            identity = next((str(c.get("value")) for c in cookies
                             if c.get("name") in ("uid", "uid_tt", "sessionid") and c.get("value")), cookie)
            external_id = hashlib.sha256(identity.encode()).hexdigest()[:32]
            accounts.append({"credential": {"cookies": cookie, **context},
                             "external_id": external_id, "label": f"豆包 · {profile}"})
        return accounts

    def models(self, credential):
        if not isinstance(credential, dict) or not _token(credential.get("cookies")):
            raise GatewayError("豆包登录态缺失，请重新导入本机账号", 401, "login_required")
        _desktop_params(credential)
        return [{"id": MODEL_ID, "name": "豆包电脑版默认模型"}] + [
            {"id": item["id"], "name": item["name"]} for item in self._catalog(credential)
            if not item["subscription_required"]]

    def _catalog(self, credential):
        params = _desktop_params(credential)
        # Cache per login and native desktop device. Neither secret becomes a
        # cache key, log field or persisted catalog entry.
        key = hashlib.sha256((credential["cookies"] + "\0" + credential["device_id"]).encode()).hexdigest()
        with self._model_lock:
            cached = self._model_cache.get(key)
            if cached is not None and cached[0] > time.monotonic():
                return cached[1]
        try:
            with self._client_factory(timeout=httpx.Timeout(30, connect=15), follow_redirects=False) as client:
                response = client.post(ORIGIN + MODEL_CATALOG_PATH, params=params,
                                       headers=_headers(credential, "application/json"),
                                       json={"language_code": "zh", "bot_id": DEFAULT_BOT_ID})
                if not response.is_success:
                    status = response.status_code if response.status_code in (401, 403, 429) else 502
                    raise GatewayError(f"豆包模型目录请求失败（HTTP {response.status_code}）",
                                       status, "models_unavailable")
                models = _catalog_models(response.json())
        except GatewayError:
            raise
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            raise GatewayError("豆包模型目录暂不可用，请检查登录状态和网络",
                               502, "models_unavailable") from None
        with self._model_lock:
            now = time.monotonic()
            self._model_cache = {cache_key: value for cache_key, value in self._model_cache.items()
                                 if value[0] > now}
            if len(self._model_cache) >= 64:
                self._model_cache.pop(next(iter(self._model_cache)))
            self._model_cache[key] = (now + MODEL_CACHE_SECONDS, models)
        return models

    @staticmethod
    def _payload(payload: dict, selection: dict | None = None) -> dict:
        text = _prompt(payload)
        if selection is not None and payload.get("model") == selection.get("id"):
            return _model_payload(text, selection)
        if payload.get("model", MODEL_ID) != MODEL_ID:
            raise GatewayError("豆包模型不存在，请从模型目录复制完整 ID", 404, "model_not_found")
        local_conversation_id = "local_" + str(uuid.uuid4().int % 10**18)
        # Doubao accepts one user message per completion; previous turns are
        # carried as labelled text, not native OpenAI conversation roles.
        message = {
            "content": json.dumps({"text": text}, ensure_ascii=False),
            "content_type": 2001, "attachments": [], "references": [],
        }
        return {
            "messages": [message],
            "completion_option": {
                "is_regen": False, "with_suggest": False,
                "need_create_conversation": True,
                "launch_stage": 1, "is_replace": False, "is_delete": False,
                "memory_type": 0, "use_deep_think": False, "use_auto_cot": False,
                "message_from": 0, "event_id": "0",
            },
            "conversation_id": "0", "section_id": "0", "reply_id": "0",
            "local_conversation_id": local_conversation_id,
            "local_message_id": str(uuid.uuid4()),
        }

    def chat(self, credential: dict, payload: dict) -> Iterator[dict]:
        if not isinstance(credential, dict) or not _token(credential.get("cookies")):
            raise GatewayError("豆包登录态缺失，请重新导入本机账号", 401, "login_required")
        _prompt(payload)  # Reject malformed content and options before any network request.
        params = _desktop_params(credential)
        selection = None
        if payload.get("model", MODEL_ID) != MODEL_ID:
            selection = next((item for item in self._catalog(credential)
                              if item["id"] == payload.get("model")), None)
            if selection is None:
                raise GatewayError("豆包模型不存在或当前账号不可用，请刷新模型目录", 404, "model_not_found")
            if selection["subscription_required"]:
                raise GatewayError("当前豆包模型需要订阅，请在豆包客户端开通后刷新模型目录",
                                   402, "subscription_required")
        request = self._payload(payload, selection)
        path = MODEL_CHAT_PATH if selection is not None else CHAT_PATH
        headers = _headers(credential)
        created, completion_id = int(time.time()), "chatcmpl-" + uuid.uuid4().hex
        emitted, finished = False, False
        block_states, previous_messages = {}, {}
        user_messages = set()
        try:
            with self._client_factory(timeout=httpx.Timeout(180, connect=20), follow_redirects=False) as client:
                with client.stream("POST", ORIGIN + path, params=params,
                                   headers=headers, json=request) as response:
                    if not response.is_success:
                        status = response.status_code if response.status_code in (400, 401, 403, 429) else 502
                        raise GatewayError(f"豆包对话失败（HTTP {response.status_code}）", status, "upstream_error")
                    if "application/json" in getattr(response, "headers", {}).get("content-type", ""):
                        response.read()
                        try:
                            value = response.json()
                        except ValueError:
                            value = {}
                        _upstream_error(value if isinstance(value, dict) else {})
                    for event_name, raw in _sse(response):
                        if raw == "[DONE]":
                            continue
                        value = _event(raw)
                        text = ""
                        if event_name:
                            if event_name in ("STREAM_ERROR", "gateway-error"):
                                _upstream_error(value)
                            if event_name == "SSE_REPLY_END":
                                if value.get("end_type") != 3:
                                    continue
                                finished = True
                                break
                            if event_name not in ("STREAM_MSG_NOTIFY", "FULL_MSG_NOTIFY", "STREAM_CHUNK"):
                                continue
                            message = value.get("message") if event_name == "FULL_MSG_NOTIFY" else value.get("meta")
                            message = message if isinstance(message, dict) else {}
                            if message.get("user_type") == 1:
                                user_messages.add(str(message.get("message_id") or ""))
                                continue
                            key = str(message.get("message_id") or value.get("message_id") or "answer")
                            if key in user_messages:
                                continue
                            blocks = block_states.setdefault(key, {})
                            if event_name == "STREAM_CHUNK":
                                operations = value.get("patch_op") or []
                                if not isinstance(operations, list):
                                    raise GatewayError("豆包流事件格式无效", 502, "invalid_stream")
                                for operation in operations:
                                    if not isinstance(operation, dict):
                                        raise GatewayError("豆包流事件格式无效", 502, "invalid_stream")
                                    _patch_blocks(blocks, operation)
                            else:
                                content = message if event_name == "FULL_MSG_NOTIFY" else value.get("content")
                                if not isinstance(content, dict):
                                    continue
                                _patch_blocks(blocks, {"patch_object": 1, "patch_type": 2,
                                                       "patch_value": content})
                            full = "".join(blocks.values())
                            previous = previous_messages.get(key, "")
                            if not full.startswith(previous):
                                raise GatewayError("豆包返回的文本发生不兼容替换", 502, "invalid_stream")
                            text = full[len(previous):]
                            previous_messages[key] = full
                        else:
                            # Installed desktop Samantha protocol: event_data is
                            # JSON, with is_delta and message_id outside message.
                            raw_type = value.get("event_type")
                            event_type = str(raw_type or "").upper()
                            event_data = value.get("event_data")
                            if isinstance(event_data, str):
                                try:
                                    event_data = json.loads(event_data)
                                except (ValueError, TypeError):
                                    raise GatewayError("豆包流事件格式无效", 502, "invalid_stream") from None
                            event_data = event_data if isinstance(event_data, dict) else {}
                            if raw_type in (2005, "2005") or event_type in ("ERR", "ERROR"):
                                _upstream_error(event_data)
                            if raw_type in (2003, "2003") or event_type in ("FIN", "DONE"):
                                finished = True
                                break
                            if raw_type not in (2001, "2001") and event_type not in ("CMPL", "MESSAGE", "TEXT"):
                                continue
                            message = event_data.get("message")
                            if isinstance(message, dict) and message.get("content_type", 2001) != 2001:
                                continue
                            text = _content_from_event(value)
                            if text is None:
                                # Final status-only CMPL packets do not replace
                                # text; an explicit empty text snapshot does.
                                continue
                            key = str(event_data.get("stream_id") or event_data.get("message_id") or "answer")
                            previous = previous_messages.get(key, "")
                            if event_data.get("is_delta") is False:
                                if not text.startswith(previous):
                                    raise GatewayError("豆包返回的文本发生不兼容替换", 502, "invalid_stream")
                                text = text[len(previous):]
                            previous_messages[key] = previous + text
                        if not text:
                            continue
                        emitted = True
                        yield {"id": completion_id, "object": "chat.completion.chunk",
                               "created": created, "model": payload.get("model", MODEL_ID),
                               "choices": [{"index": 0, "delta": {"content": text},
                                             "finish_reason": None}]}
                    if not emitted:
                        raise GatewayError("豆包未返回有效的对话流", 502, "invalid_stream")
                    if not finished:
                        raise GatewayError("豆包对话流提前结束", 502, "invalid_stream")
                    yield {"id": completion_id, "object": "chat.completion.chunk",
                           "created": created, "model": payload.get("model", MODEL_ID),
                           "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        except httpx.HTTPError as exc:
            raise GatewayError("豆包对话连接中断", 502, "upstream_unavailable") from exc

    def checkin(self, credential, dry=False):
        # Keep each imported account pinned to its own saved Cookie.
        result = protocol.checkin_http(dry=dry, credential=credential)
        status = result.get("status") if isinstance(result, dict) else "failed"
        return {"status": status, "message": result.get("message", "豆包签到结果未知")}
