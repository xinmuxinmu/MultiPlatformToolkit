"""China Mobile cloud AI text adapter, independently implemented from wire fields.

Only the fixed first-party endpoints receive credentials. Model selection is
account-wide, so its update and the entire response share a user-level lock.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime
import json
import math
import re
import threading
import time
import uuid

import requests

from modules.ai_gateway.base import GatewayError
from .mcloud_login import MCloudQrLogin

ORIGIN = "https://ai.yun.139.com"
USER_URL = "https://user-njs.yun.139.com/user/getUser"
CHAT_PATH = "/api/outer/assistant/chat/v2/add"
CONFIG_PATH = "/api/outer/assistant/chat/config"
CHANNEL = "101"
CLIENT_INFO = "||9|7.18.1|shell|shellVs|visitorId||android 13||||||"
MAX_EVENT_BYTES = 4 * 1024 * 1024
STREAM_TIMEOUT = 300
_locks_guard = threading.Lock()
_account_locks = {}
_IGNORED_GENERATION_PARAMETERS = (
    "frequency_penalty", "max_completion_tokens", "max_tokens",
    "presence_penalty", "seed", "temperature", "top_p",
)


def _string(value, limit=8192):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and not any(
        ord(char) < 32 or ord(char) == 127 for char in value)


def _authorization(value):
    if not _string(value):
        raise GatewayError("请输入完整的中国移动云盘 Basic 授权串", 400, "invalid_credential")
    match = re.fullmatch(r"Basic\s+([A-Za-z0-9+/=]+)", value.strip(), re.I)
    try:
        if not match:
            raise ValueError()
        decoded = base64.b64decode(match[1], validate=True).decode("utf-8")
        prefix, account, token = decoded.split(":", 2)
        if prefix not in ("mobile", "pc") or not re.fullmatch(r"1[3-9]\d{9}", account) or not _string(token):
            raise ValueError()
    except (ValueError, UnicodeError, binascii.Error):
        raise GatewayError("中国移动云盘 Basic 授权串格式无效", 400, "invalid_credential") from None
    return "Basic " + match[1], account


def _lock(user_id):
    with _locks_guard:
        return _account_locks.setdefault(user_id, threading.Lock())


def _events(response, started):
    event, data, size = "", [], 0
    for raw in response.iter_lines():
        if time.monotonic() - started > STREAM_TIMEOUT:
            raise GatewayError("中国移动云盘对话超时", 504, "upstream_timeout")
        try:
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        except UnicodeError:
            raise GatewayError("中国移动云盘流编码无效", 502, "invalid_stream") from None
        if not isinstance(line, str):
            raise GatewayError("中国移动云盘流事件无效", 502, "invalid_stream")
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            value = line[5:].lstrip(" ")
            size += len(value.encode("utf-8"))
            if size > MAX_EVENT_BYTES:
                raise GatewayError("中国移动云盘流事件过大", 502, "invalid_stream")
            data.append(value)
        elif not line:
            if data or event == "error":
                yield event, "\n".join(data)
            event, data, size = "", [], 0
    if data or event == "error":
        yield event, "\n".join(data)


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list) and all(isinstance(block, dict) and block.get("type") == "text"
                                         and isinstance(block.get("text"), str) for block in content):
        return "\n".join(block["text"] for block in content)
    raise GatewayError("中国移动云盘当前仅支持文本消息", 400, "unsupported_content")


class _TextState:
    """Track the source protocol's unlabelled incremental/snapshot text.

    Equal ordinary packets remain deltas (e.g. two 哈 packets). A growing
    prefix establishes snapshot mode; terminal packets may carry a complete
    snapshot. With no upstream mode bit, prefix-shaped deltas are inherently
    ambiguous; this is compatibility inference rather than a wire guarantee.
    """

    def __init__(self):
        self.total = ""
        self.previous = ""
        self.snapshot = False

    def feed(self, text, terminal):
        if not text:
            return ""
        if terminal and self.total and text.startswith(self.total):
            increment = text[len(self.total):]
        elif self.snapshot and text.startswith(self.previous):
            increment = text[len(self.previous):]
        elif self.previous and self.total == self.previous and len(text) > len(self.previous) and text.startswith(self.previous):
            self.snapshot = True
            increment = text[len(self.previous):]
        else:
            increment = text
            self.snapshot = False
        self.previous = text
        self.total += increment
        return increment


def _validate_generation_hints(payload):
    ranges = {"temperature": (0, 2), "top_p": (0, 1),
              "frequency_penalty": (-2, 2), "presence_penalty": (-2, 2)}
    for field in _IGNORED_GENERATION_PARAMETERS:
        value = payload.get(field)
        if value is None:
            continue
        if field in ranges:
            lower, upper = ranges[field]
            valid = (isinstance(value, (int, float)) and not isinstance(value, bool) and
                     (not isinstance(value, float) or math.isfinite(value)) and lower <= value <= upper)
        else:
            valid = (isinstance(value, int) and not isinstance(value, bool) and
                     (field == "seed" or value > 0))
        if not valid:
            raise GatewayError(f"中国移动云盘参数 {field} 的类型或范围无效", 400, "unsupported_parameter")


def _dialogue(payload):
    if not isinstance(payload, dict):
        raise GatewayError("聊天请求必须是对象", 400, "invalid_request")
    for field in ("tools", "functions"):
        if payload.get(field) is not None and payload[field] != []:
            raise GatewayError(f"中国移动云盘暂不支持工具调用（{field}）", 400, "unsupported_parameter")
    for field in ("tool_choice", "function_call"):
        if payload.get(field) is not None and payload[field] != "none":
            raise GatewayError(f"中国移动云盘暂不支持工具调用（{field}）", 400, "unsupported_parameter")
    for field in ("parallel_tool_calls", "logprobs"):
        if payload.get(field) is not None and payload[field] is not False:
            raise GatewayError(f"中国移动云盘暂不支持参数 {field}", 400, "unsupported_parameter")
    if payload.get("stop") is not None and payload["stop"] != []:
        raise GatewayError("中国移动云盘暂不支持非空 stop 停止词", 400, "unsupported_parameter")
    if payload.get("response_format") is not None and payload["response_format"] != {"type": "text"}:
        raise GatewayError("中国移动云盘暂不支持所请求的 response_format", 400, "unsupported_parameter")
    allowed = {"model", "messages", "stream", "stream_options", "n", "reasoning_effort",
               "thinking", "enable_thinking", "enable_reasoning", "web_search",
               "tools", "functions", "tool_choice", "function_call", "parallel_tool_calls",
               "stop", "response_format", "logprobs", *_IGNORED_GENERATION_PARAMETERS}
    unknown = [key for key in payload if key not in allowed]
    if unknown:
        names = sorted({key if isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key)
                        else "invalid_field" for key in unknown})
        fields = "、".join(names[:8]) + ("等" if len(names) > 8 else "")
        raise GatewayError("中国移动云盘不支持生成参数：" + fields, 400, "unsupported_parameter")
    _validate_generation_hints(payload)
    if "n" in payload and (isinstance(payload["n"], bool) or payload["n"] != 1):
        raise GatewayError("中国移动云盘仅支持 n=1", 400, "unsupported_parameter")
    options = payload.get("stream_options")
    if options is not None and (not isinstance(options, dict) or set(options) - {"include_usage"}
                                or ("include_usage" in options and not isinstance(options["include_usage"], bool))):
        raise GatewayError("stream_options 格式无效", 400, "unsupported_parameter")
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        raise GatewayError("messages 必须是非空数组", 400, "invalid_messages")
    system, conversation = [], []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ("system", "user", "assistant"):
            raise GatewayError("中国移动云盘仅支持 system、user、assistant 消息", 400, "unsupported_content")
        if any(field in message for field in ("tool_calls", "tool_call_id", "function_call")):
            raise GatewayError("中国移动云盘暂不支持工具调用历史", 400, "unsupported_content")
        text = _text(message.get("content"))
        if message["role"] == "system":
            system.append(text)
        else:
            conversation.append((message["role"], text))
    if not conversation or conversation[-1][0] != "user" or not conversation[-1][1].strip():
        raise GatewayError("最后一条消息须为非空 user 文本", 400, "invalid_messages")
    dialogue = conversation[0][1] if len(conversation) == 1 else "\n\n".join(
        f"[{role}]\n{text}" for role, text in conversation)
    thinking = False
    effort = payload.get("reasoning_effort")
    if effort is not None:
        if effort not in ("none", "off", "low", "medium", "high", "max", "minimal", "xhigh"):
            raise GatewayError("不支持的 reasoning_effort", 400, "unsupported_parameter")
        thinking = effort not in ("none", "off")
    for field in ("thinking", "enable_thinking", "enable_reasoning", "web_search"):
        if field in payload and not isinstance(payload[field], bool):
            raise GatewayError("思考及联网搜索开关必须为布尔值", 400, "unsupported_parameter")
    flags = [payload[field] for field in ("thinking", "enable_thinking", "enable_reasoning") if field in payload]
    if flags:
        thinking = all(flags)
    return dialogue, "\n\n".join(system), thinking


class MCloudProvider:
    id = "mcloud"
    name = "中国移动云盘（灵犀）"
    ignored_generation_parameters = _IGNORED_GENERATION_PARAMETERS
    capabilities = dict(login=True, local_import=False, credential_import=True, chat=True, checkin=False,
                        tools_supported=False, api_formats=["openai-chat-completions"],
                        reason="支持官方 App/微信扫码、导入本人 Basic 凭据及文本对话；采样及长度参数按上游默认处理；扫码待确认链路已验证，完整账号对话尚待本人授权联调；不支持工具与附件")

    def __init__(self, http=None):
        self.http = http or requests.Session()
        self.login = MCloudQrLogin(self.http)

    @classmethod
    def ignored_parameters(cls, payload):
        if not isinstance(payload, dict):
            return []
        return sorted(field for field in cls.ignored_generation_parameters if payload.get(field) is not None)

    def start_login(self, options=None):
        return self.login.start()

    def poll_login(self, session):
        result = self.login.poll(session)
        if result.get("status") != "authorized":
            return result
        authorization = "Basic " + base64.b64encode(
            f"pc:{result['account']}:{result['token']}".encode("utf-8")).decode("ascii")
        # Validate the returned credential through the same first-party identity
        # and model checks as manual import before it enters the account store.
        return {"status": "authorized", **self.import_credential({"authorization": authorization})}

    @staticmethod
    def _identity(credential):
        if not isinstance(credential, dict) or not _string(credential.get("user_id"), 256):
            raise GatewayError("中国移动云盘账号身份缺失，请重新导入", 401, "invalid_credential")
        authorization, _ = _authorization(credential.get("authorization"))
        return authorization, credential["user_id"]

    def _request(self, url, authorization, *, version="v2", stream=False, body=None):
        headers = {"Authorization": authorization, "Content-Type": "application/json",
                   "Accept": "text/event-stream" if stream else "application/json",
                   "x-yun-app-channel": CHANNEL, "x-yun-client-info": CLIENT_INFO, "Cookie": ""}
        if url != USER_URL:
            headers.update({"x-yun-api-version": version, "x-yun-tid": str(uuid.uuid4())})
        response = self.http.request("POST", url, headers=headers, json=body or {},
                                     stream=stream, timeout=(15, 120 if stream else 20), allow_redirects=False)
        if not 200 <= response.status_code < 300:
            status = response.status_code
            response.close()
            if status in (401, 403):
                raise GatewayError("中国移动云盘授权已失效或无权限，请重新导入", status, "credential_expired")
            raise GatewayError(f"中国移动云盘接口返回 HTTP {status}",
                               429 if status == 429 else 502, "upstream_error")
        return response

    def _json(self, url, authorization, body, *, require_success=True):
        response = None
        try:
            response = self._request(url, authorization, body=body)
            result = response.json()
            if not isinstance(result, dict):
                raise GatewayError("中国移动云盘拒绝了请求，请检查授权与账号权限", 502, "upstream_error")
            code = str(result.get("code") or "")
            if (result.get("success") is False or result.get("error") or
                    (result.get("success") is not True and code.strip("0")) or
                    (require_success and result.get("success") is not True)):
                raise GatewayError("中国移动云盘拒绝了请求，请检查授权与账号权限", 502, "upstream_error")
            data = result.get("data", {})
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except requests.Timeout:
            raise GatewayError("中国移动云盘接口请求超时", 504, "upstream_timeout") from None
        except requests.RequestException:
            raise GatewayError("中国移动云盘接口连接失败", 502, "upstream_unavailable") from None
        except (ValueError, TypeError):
            raise GatewayError("中国移动云盘接口响应无效", 502, "invalid_upstream_response") from None
        finally:
            if response is not None:
                response.close()

    def import_credential(self, options):
        if not isinstance(options, dict):
            raise GatewayError("凭据须为对象", 400, "invalid_credential")
        authorization = options.get("authorization")
        if authorization is None or (isinstance(authorization, str) and not authorization.strip()):
            account = options.get("account")
            token = options.get("realToken", options.get("real_token"))
            if not _string(account, 32) or not _string(token):
                raise GatewayError("请填写 Basic 授权串，或手机号和 realToken", 400, "invalid_credential")
            authorization = "Basic " + base64.b64encode(f"mobile:{account}:{token}".encode()).decode()
        authorization, account = _authorization(authorization)
        result = self._json(USER_URL, authorization, {}, require_success=False)
        user_id = result.get("userDomainId")
        if isinstance(user_id, int) and not isinstance(user_id, bool):
            user_id = str(user_id)
        if not _string(user_id, 256):
            raise GatewayError("中国移动云盘未返回有效账号身份", 502, "invalid_identity")
        supplied_id = options.get("user_id") or options.get("userId")
        if isinstance(supplied_id, str):
            supplied_id = supplied_id.strip() or None
        if supplied_id is not None and supplied_id != user_id:
            raise GatewayError("所填 userId 与授权账号不一致", 400, "credential_identity_mismatch")
        credential = dict(authorization=authorization, account=account, user_id=user_id)
        self.models(credential)
        return dict(credential=credential, external_id=user_id, label="中国移动云盘 " + account[:3] + "****" + account[-4:])

    def models(self, credential):
        authorization, user_id = self._identity(credential)
        data = self._json(ORIGIN + CONFIG_PATH + "/get", authorization,
                          dict(userId=user_id, sourceChannel=CHANNEL, versionInfo={"h5Version": "2.4.2"}))
        rows = data.get("modelList")
        if not isinstance(rows, list):
            raise GatewayError("中国移动云盘模型目录无效", 502, "invalid_upstream_response")
        models, seen = [], set()
        for row in rows:
            if not isinstance(row, dict) or not _string(row.get("modelType"), 256):
                continue
            model = row["modelType"]
            if model not in seen:
                models.append({"id": model})
                seen.add(model)
        return models

    def chat(self, credential, payload):
        dialogue, system, thinking = _dialogue(payload)
        authorization, user_id = self._identity(credential)
        model = payload.get("model")
        if not _string(model, 256):
            raise GatewayError("请选择中国移动云盘模型", 400, "invalid_model")
        account_lock = _lock(user_id)
        if not account_lock.acquire(timeout=30):
            raise GatewayError("该中国移动云盘账号正在生成回答，请稍后重试", 429, "account_busy")
        response = None
        try:
            if model not in {row["id"] for row in self.models(credential)}:
                raise GatewayError("该模型不在当前中国移动云盘账号的可用列表中", 400, "model_not_available")
            settings = dict(userId=user_id, sourceChannel=CHANNEL, modelType=model, modelThinkingStatus=thinking)
            if "web_search" in payload:
                settings["networkSearchStatus"] = payload["web_search"]
            self._json(ORIGIN + CONFIG_PATH, authorization, settings)
            body = dict(userId=user_id, sessionId="", applicationType="chat", applicationId="",
                        sourceChannel=CHANNEL, dialogueInput=dict(
                            dialogue=dialogue, prompt=system, inputTime=datetime.now().astimezone().isoformat(timespec="milliseconds"),
                            enableModelThinking=thinking, enableForceLlm=True, enableAllNetworkSearch=False,
                            enableKnowledgeAndNetworkSearch=False, enableRegenerate=False,
                            versionInfo={"h5Version": "2.4.2"}, extInfo="{}", sortInfo={}, attachment={}))
            if payload.get("web_search"):
                body["dialogueInput"]["enableForceNetworkSearch"] = True
            response = self._request(ORIGIN + CHAT_PATH, authorization, version="v1", stream=True, body=body)
            if "text/event-stream" not in response.headers.get("Content-Type", "").lower():
                raise GatewayError("中国移动云盘未返回 SSE 对话流", 502, "invalid_stream")
            completion_id, created = "chatcmpl-" + uuid.uuid4().hex, int(time.time())
            text_state, reasoning_state = _TextState(), _TextState()
            finished, sent_role = False, False

            def chunk(delta, finish=None):
                return dict(id=completion_id, object="chat.completion.chunk", created=created, model=model,
                            choices=[dict(index=0, delta=delta, finish_reason=finish)])

            for event, raw in _events(response, time.monotonic()):
                if event.lower() == "error":
                    raise GatewayError("中国移动云盘对话流返回错误", 502, "upstream_error")
                if raw == "[DONE]":
                    break
                try:
                    value = json.loads(raw)
                except (ValueError, TypeError):
                    raise GatewayError("中国移动云盘流事件不是有效 JSON", 502, "invalid_stream") from None
                if not isinstance(value, dict):
                    raise GatewayError("中国移动云盘流事件格式无效", 502, "invalid_stream")
                if value.get("success") is False or "error" in value:
                    raise GatewayError("中国移动云盘模型返回错误，请检查授权、额度及输入长度", 502, "upstream_error")
                data = value.get("data", {})
                if not isinstance(data, dict) or not isinstance(data.get("flowResult", {}), dict):
                    raise GatewayError("中国移动云盘流事件格式无效", 502, "invalid_stream")
                flow = data.get("flowResult", {})
                if any(str(container.get("errorCode") or "").strip("0") for container in (data, flow)):
                    raise GatewayError("中国移动云盘模型返回错误", 502, "upstream_error")
                if flow.get("modelType") and flow["modelType"] != model:
                    raise GatewayError("中国移动云盘实际回复模型与所选模型不同，请重试", 502, "model_mismatch")
                errors = [flow.get("errorMessage"), flow.get("errorMsg")]
                if any(isinstance(error, str) and re.search(r"失败|错误|异常|超时|拒绝|无效|error|fail|timeout|denied|invalid", error, re.I)
                       for error in errors):
                    raise GatewayError("中国移动云盘模型返回错误", 502, "upstream_error")
                finish = flow.get("finishReason") or data.get("finishReason")
                if finish and finish != "stop":
                    raise GatewayError("中国移动云盘返回未支持的结束状态", 502, "invalid_stream")
                terminal = finish == "stop" or data.get("isTypeWriteEnd") is True
                delta = {}
                for source, target, state in (("outContent", "content", text_state), ("reasoningContent", "reasoning_content", reasoning_state)):
                    incoming = flow.get(source, "")
                    if source == "outContent" and not incoming:
                        incoming = data.get("content") or data.get("text") or ""
                    if not isinstance(incoming, str):
                        raise GatewayError("中国移动云盘返回无效文本增量", 502, "invalid_stream")
                    increment = state.feed(incoming, terminal)
                    if increment and (target == "content" or thinking):
                        delta[target] = increment
                if len(text_state.total) + len(reasoning_state.total) > 8 * 1024 * 1024:
                    raise GatewayError("中国移动云盘回复过大", 502, "invalid_stream")
                if delta:
                    if not sent_role:
                        delta["role"] = "assistant"
                        sent_role = True
                    yield chunk(delta)
                finished = finished or terminal
            if not finished:
                raise GatewayError("中国移动云盘对话流提前中断", 502, "incomplete_stream")
            if not text_state.total.strip():
                raise GatewayError("中国移动云盘未返回有效回答", 502, "empty_response")
            yield chunk({}, "stop")
        except requests.Timeout:
            raise GatewayError("中国移动云盘对话超时", 504, "upstream_timeout") from None
        except requests.RequestException:
            raise GatewayError("中国移动云盘对话连接中断", 502, "upstream_unavailable") from None
        finally:
            if response is not None:
                response.close()
            account_lock.release()
