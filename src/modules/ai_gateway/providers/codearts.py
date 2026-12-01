"""CodeArts local credentials, live model catalog and signed text chat.

The installed Huawei authentication extension uses Chromium AES-GCM with a
current-user DPAPI key. OAuth renewal requires the persisted PKCE verifier and
DPoP key pair. See docs/modules/ai_checkin/codearts_gateway_protocol.md.
"""
from __future__ import annotations

import base64
import copy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qsl, quote, unquote, urlsplit
import uuid

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.client_compat import ignored_parameters, validate_client_options


STS = "https://sts.cn-north-4.myhuaweicloud.com"
SECRET_KEY = 'secret://{"extensionId":"huaweicloud.authentication","key":"HuaweiCloudSession"}'
CLIENT_ID = "codearts-agent"
API_HOST = "https://snap-access.cn-north-4.myhuaweicloud.com"
MODEL_PATH = "/v1/model/builtin"
CHAT_PATH = "/api/v2/chat/completions"
FORWARDED_HINTS = frozenset({"temperature", "top_p", "max_tokens", "max_completion_tokens"})


def _signed_headers(method, url, credential, body="", headers=None, timestamp=None):
    """Match the installed Huawei extension's SDK-HMAC-SHA256 signer."""
    for field in ("access_key_id", "secret_access_key", "security_token"):
        value = credential.get(field)
        if not isinstance(value, str) or not value or any(c in value for c in "\r\n"):
            raise GatewayError("CodeArts 登录凭据不完整，请重新导入账号", 401, "invalid_credential")
    values = {"Content-Type": "application/json", "X-Security-Token": credential["security_token"]}
    for name, value in (headers or {}).items():
        existing = next((key for key in values if key.lower() == name.lower()), name)
        values[existing] = value
    date_key = next((key for key in values if key.lower() == "x-sdk-date"), "X-Sdk-Date")
    values.setdefault(date_key, timestamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    if any(not isinstance(value, str) or any(c in name + value for c in "\r\n")
           for name, value in values.items()):
        raise GatewayError("CodeArts 请求头无效", 400, "invalid_request")
    parts = urlsplit(url)
    # decodeURI preserves encoded URI delimiters; querystring.escape leaves
    # !'()* unescaped. Reproduce both before adding the mandatory trailing /.
    protected = re.sub(r"%(?:2[fF]|3[aAbBdDfF]|2[346bBcC]|4[0])",
                       lambda match: "%25" + match.group()[1:], parts.path)
    path = unquote(protected, errors="strict")
    uri = "/".join(quote(segment, safe="!'()*~") for segment in path.split("/"))
    if not uri.endswith("/"):
        uri += "/"
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    canonical_query = "&".join(quote(key, safe="!'()*~") + "=" + quote(query[key], safe="!'()*~")
                               for key in sorted(query))
    lower = {name.lower(): value.strip() for name, value in values.items()}
    names = ";".join(sorted(lower))
    canonical_headers = "".join(name + ":" + lower[name] + "\n" for name in sorted(lower))
    payload = body if method.upper() in ("PUT", "PATCH", "POST") else ""
    digest = lower.get("x-sdk-content-sha256") or hashlib.sha256(payload.encode("utf-8")).hexdigest()
    canonical = "\n".join((method, uri, canonical_query, canonical_headers, names, digest))
    to_sign = "\n".join(("SDK-HMAC-SHA256", values[date_key], hashlib.sha256(canonical.encode("utf-8")).hexdigest()))
    signature = hmac.new(credential["secret_access_key"].encode("utf-8"),
                         to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    values["Authorization"] = ("SDK-HMAC-SHA256 Access=" + credential["access_key_id"]
                               + ", SignedHeaders=" + names + ", Signature=" + signature)
    return values


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _expiry(value) -> float:
    try:
        if isinstance(value, (int, float)):
            return value / 1000 if value > 1e12 else float(value)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0


def _dpop(context: dict, method: str, url: str) -> str:
    """ES256 DPoP matching the installed extension, with a fresh nonce per call."""
    try:
        pair = context["dpopKeyPair"]
        private = pair["privateKeyJwk"]
        public = pair["publicKeyJwk"]
        if private.get("crv") != "P-256" or private.get("kty") != "EC":
            raise ValueError()
        d = private["d"]
        scalar = int.from_bytes(base64.urlsafe_b64decode(d + "=" * (-len(d) % 4)), "big")
        key = ec.derive_private_key(scalar, ec.SECP256R1())
        # The header includes the public JWK only, even if a malformed local
        # record accidentally placed private fields in publicKeyJwk.
        jwk = {name: public[name] for name in ("kty", "crv", "x", "y")}
        derived = key.public_key().public_numbers()
        if jwk != dict(kty="EC", crv="P-256", x=_b64(derived.x.to_bytes(32, "big")),
                       y=_b64(derived.y.to_bytes(32, "big"))):
            raise ValueError()
        header = dict(alg="ES256", typ="dpop+jwt", jwk=jwk)
        claims = dict(htm=method.upper(), htu=url, iat=int(time.time()), jti=secrets.token_hex(32))
        parts = [_b64(json.dumps(item, separators=(",", ":")).encode()) for item in (header, claims)]
        message = ".".join(parts).encode("ascii")
        r, s = decode_dss_signature(key.sign(message, ec.ECDSA(hashes.SHA256())))
        return ".".join([*parts, _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))])
    except (KeyError, ValueError, TypeError):
        raise GatewayError("CodeArts 本地 DPoP 登录上下文无效，请重新导入账号", 401, "invalid_credential") from None


def _read_session(profile: Path, decrypt_key=None) -> dict | None:
    local_state = profile / "Local State"
    database = profile / "User" / "globalStorage" / "state.vscdb"
    if not local_state.is_file() or not database.is_file():
        return None
    if decrypt_key is None:
        from modules.ai_gateway.store import _dpapi
        decrypt_key = lambda value: _dpapi(value, decrypt=True)
    try:
        state = json.loads(local_state.read_text(encoding="utf-8"))
        wrapped = base64.b64decode(state["os_crypt"]["encrypted_key"], validate=True)
        if not wrapped.startswith(b"DPAPI"):
            raise ValueError()
        key = decrypt_key(wrapped[5:])
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=3)
        try:
            row = connection.execute("SELECT value FROM ItemTable WHERE key=?", (SECRET_KEY,)).fetchone()
        finally:
            connection.close()
        if not row:
            return None
        encoded = json.loads(row[0])
        raw = bytes(encoded["data"])
        if raw[:3] not in (b"v10", b"v11") or len(raw) < 31:
            raise ValueError()
        value = json.loads(AESGCM(key).decrypt(raw[3:15], raw[15:], None))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except GatewayError:
        raise
    except Exception:
        # No raw database/crypto exception may expose credential material.
        raise GatewayError("CodeArts 本地登录凭据无法解密，请使用当前 Windows 用户重新登录后导入",
                           401, "local_import_failed") from None


class CodeArtsProvider:
    id = "codearts"
    name = "CodeArts Agent"
    capabilities = dict(login=False, local_import=True, chat=True, checkin=False,
                        tools_supported=False, thinking_supported=False,
                        api_formats=["openai-chat-completions"],
                        reason="支持本地导入、自动续期、动态模型目录及多轮纯文本聊天；暂不支持工具、图片和思考开关")

    @staticmethod
    def ignored_parameters(payload):
        return [name for name in ignored_parameters(payload) if name not in FORWARDED_HINTS]

    def __init__(self, client_factory=None, profile_dirs=None):
        self._client_factory = client_factory or httpx.Client
        self._profile_dirs = profile_dirs

    def import_local(self) -> list[dict]:
        appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        profiles = self._profile_dirs or [appdata / "codearts-agent", appdata / "codearts"]
        results, seen = [], set()
        for profile in profiles:
            session = _read_session(Path(profile).resolve())
            if not session:
                continue
            account = session.get("account") or {}
            external_id = str(account.get("id") or session.get("id") or "")
            credential = dict(access_key_id=session.get("accessKey"), secret_access_key=session.get("secretKey"),
                              security_token=session.get("securityToken") or session.get("securitytoken"),
                              expires_at=_expiry(session.get("expires_at")), domain_id=session.get("domainId") or "",
                              user_id=external_id, refresh_token=session.get("refresh_token") or "",
                              login_context=copy.deepcopy(session.get("loginContext") or {}))
            if not external_id or external_id in seen:
                continue
            if not all(credential.get(k) for k in ("access_key_id", "secret_access_key", "security_token")):
                raise GatewayError("CodeArts 本地登录凭据不完整", 401, "local_import_failed")
            # The gateway immediately persists every returned credential in
            # its own DPAPI vault. Renewing here avoids exporting an expired
            # AK/SK pair and records the replacement refresh token atomically.
            if credential["expires_at"] <= time.time() + 120:
                self._refresh(credential)
            seen.add(external_id)
            results.append(dict(credential=credential, external_id=external_id,
                                label=str(account.get("label") or external_id)))
        return results

    def _refresh(self, credential: dict) -> None:
        if float(credential.get("expires_at") or 0) > time.time() + 120:
            return
        context = credential.get("login_context") or {}
        verifier = (context.get("pkcePair") or {}).get("codeVerifier")
        refresh = credential.get("refresh_token")
        if not verifier or not refresh:
            raise GatewayError("CodeArts 临时凭据已过期，请重新导入登录账号", 401, "login_expired")
        url = STS + "/v1/oauth2/tokens"
        proof = _dpop(context, "POST", url)
        try:
            with self._client_factory(timeout=60, follow_redirects=False) as client:
                response = client.post(url, data=dict(client_id=CLIENT_ID, code_verifier=verifier,
                                                      grant_type="refresh_token", refresh_token=refresh),
                                       headers={"DPoP": proof, "Content-Type": "application/x-www-form-urlencoded"})
            if response.status_code != 200:
                raise GatewayError("CodeArts 登录续期失败，请重新登录后导入", 401, "login_expired")
            data = response.json()
            tokens = data.get("credentials") or {}
            new_expiry = _expiry(tokens.get("expiration"))
            if not all(tokens.get(k) for k in ("access_key_id", "secret_access_key", "security_token")) or new_expiry <= time.time():
                raise GatewayError("CodeArts 续期响应不完整", 502, "upstream_error")
            credential.update(access_key_id=tokens["access_key_id"], secret_access_key=tokens["secret_access_key"],
                              security_token=tokens["security_token"], expires_at=new_expiry,
                              refresh_token=data.get("refresh_token") or refresh)
        except GatewayError:
            raise
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise GatewayError("CodeArts 登录续期请求失败", 502, "upstream_error") from None

    @staticmethod
    def _check_http(response):
        status = response.status_code
        if status in (401, 403):
            raise GatewayError("CodeArts 登录态无效或无模型访问权限，请重新登录后导入", status, "credential_expired")
        if status == 429:
            raise GatewayError("CodeArts 请求限流，请稍后重试", 429, "rate_limited")
        if status != 200:
            raise GatewayError(f"CodeArts 接口返回 HTTP {status}",
                               status if status in (400, 402, 404) else 502, "upstream_error")

    def models(self, credential):
        self._refresh(credential)
        url = API_HOST + MODEL_PATH
        headers = _signed_headers("GET", url, credential, headers={
            "Agent-Type": "PromptCenter", "X-Language": "zh-cn",
            "x-snap-traceid": str(uuid.uuid4()), "x-auth-token": ""})
        try:
            with self._client_factory(timeout=30, follow_redirects=False) as client:
                response = client.get(url, headers=headers)
                self._check_http(response)
                data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("builtinModels"), list):
                raise ValueError()
            result, seen = [], set()
            for row in data["builtinModels"]:
                if (not isinstance(row, dict) or row.get("enable") is not True
                        or row.get("display_enabled") is not True
                        or row.get("model_category") != "文本生成"):
                    continue
                model = row.get("model_id")
                name = row.get("model_name")
                if (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", model)
                        or model in seen):
                    continue
                seen.add(model)
                result.append({"id": model, "name": name if isinstance(name, str) else model})
            if not result:
                raise ValueError()
            return result
        except httpx.HTTPError:
            raise GatewayError("CodeArts 模型目录连接失败", 502, "upstream_unavailable") from None
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("CodeArts 模型目录响应无效", 502, "invalid_response") from None

    @staticmethod
    def _prepare(payload):
        validate_client_options(payload, "CodeArts", {"model", "messages", "stream", "n"})
        if (not isinstance(payload.get("stream", True), bool)
                or type(payload.get("n", 1)) is not int or payload.get("n", 1) != 1):
            raise GatewayError("CodeArts 仅支持 n=1 和布尔 stream", 400, "unsupported_parameter")
        model, messages = payload.get("model"), payload.get("messages")
        if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", model):
            raise GatewayError("CodeArts 需要目录中的模型 ID", 400, "invalid_model")
        if not isinstance(messages, list) or not messages:
            raise GatewayError("CodeArts 需要非空消息数组", 400, "invalid_messages")
        prepared = []
        for message in messages:
            if (not isinstance(message, dict) or set(message) - {"role", "content"}
                    or message.get("role") not in ("system", "user", "assistant")):
                raise GatewayError("CodeArts 当前仅支持 system/user/assistant 纯文本消息", 400, "unsupported_messages")
            content = message.get("content")
            if isinstance(content, list) and all(isinstance(part, dict) and part.get("type") == "text"
                    and isinstance(part.get("text"), str) and set(part) <= {"type", "text"} for part in content):
                content = "\n".join(part["text"] for part in content)
            if not isinstance(content, str) or not content.strip():
                raise GatewayError("CodeArts 当前仅支持非空纯文本内容", 400, "unsupported_content")
            prepared.append({"role": message["role"], "content": content})
        if not any(message["role"] == "user" for message in prepared):
            raise GatewayError("CodeArts 需要至少一条 user 消息", 400, "invalid_messages")
        if payload.get("max_tokens") is not None and payload.get("max_completion_tokens") is not None:
            raise GatewayError("CodeArts 请只设置一种最大 token 参数", 400, "unsupported_parameter")
        body = {"model": model, "messages": prepared, "stream": True,
                "stream_options": {"include_usage": True}}
        body.update({name: payload[name] for name in FORWARDED_HINTS if payload.get(name) is not None})
        return body

    @staticmethod
    def _events(response):
        lines, size, event = [], 0, ""
        for line in response.iter_lines():
            if not isinstance(line, str) or len(line) > 1024 * 1024:
                raise GatewayError("CodeArts 聊天流事件无效", 502, "invalid_stream")
            if not line:
                if lines:
                    raw = "\n".join(lines)
                    if event == "error":
                        raise GatewayError("CodeArts 聊天服务返回错误事件", 502, "upstream_error")
                    yield raw
                lines, size, event = [], 0, ""
            elif line.startswith("data:"):
                value = line[5:].lstrip(" ")
                size += len(value.encode("utf-8"))
                if size > 4 * 1024 * 1024:
                    raise GatewayError("CodeArts 聊天流事件过大", 502, "invalid_stream")
                lines.append(value)
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif not line.startswith((":", "id:", "retry:")):
                raise GatewayError("CodeArts 聊天流字段无效", 502, "invalid_stream")
        if lines:
            raise GatewayError("CodeArts 聊天流事件提前结束", 502, "incomplete_stream")

    def chat(self, credential, payload):
        body = self._prepare(payload)
        if body["model"] not in {row["id"] for row in self.models(credential)}:
            raise GatewayError("CodeArts 当前目录中没有该模型", 400, "invalid_model")
        url = API_HOST + CHAT_PATH
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        headers = _signed_headers("POST", url, credential, encoded, headers={
            "X-Language": "zh-cn", "x-snap-traceid": str(uuid.uuid4())})
        completion_id, created = "chatcmpl-" + uuid.uuid4().hex, int(time.time())
        emitted, role_sent, done, finish, usage = False, False, False, None, None

        def chunk(delta, reason=None):
            return {"id": completion_id, "object": "chat.completion.chunk", "created": created,
                    "model": body["model"], "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}

        try:
            with self._client_factory(timeout=httpx.Timeout(180, connect=20), follow_redirects=False) as client:
                with client.stream("POST", url, headers=headers, content=encoded.encode("utf-8")) as response:
                    self._check_http(response)
                    if "text/event-stream" not in response.headers.get("content-type", "").lower():
                        raise GatewayError("CodeArts 没有返回 SSE 聊天流", 502, "invalid_stream")
                    for raw in self._events(response):
                        if raw.strip() == "[DONE]":
                            done = True
                            break
                        frame = json.loads(raw)
                        if not isinstance(frame, dict):
                            raise ValueError()
                        if (frame.get("error") is not None or frame.get("error_code") not in (None, 0, "0")
                                or frame.get("error_msg") or frame.get("errorMsg")):
                            raise GatewayError("CodeArts 聊天请求被上游拒绝", 502, "upstream_error")
                        if frame.get("usage") is not None:
                            counts = frame["usage"]
                            keys = ("prompt_tokens", "completion_tokens", "total_tokens")
                            if not isinstance(counts, dict) or any(
                                    counts.get(key) is not None and (type(counts[key]) is not int or counts[key] < 0)
                                    for key in keys):
                                raise ValueError()
                            if all(counts.get(key) is not None for key in keys[:2]):
                                usage = {key: counts[key] for key in keys[:2]}
                                usage["total_tokens"] = (counts["total_tokens"] if counts.get("total_tokens") is not None
                                                         else counts["prompt_tokens"] + counts["completion_tokens"])
                        choices = frame.get("choices")
                        if not isinstance(choices, list) or len(choices) > 1:
                            raise ValueError()
                        for choice in choices:
                            if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                                raise ValueError()
                            delta = choice.get("delta")
                            if delta is None and choice.get("finish_reason"):
                                delta = {}
                            if not isinstance(delta, dict) or delta.get("role") not in (None, "assistant"):
                                raise ValueError()
                            if (delta.get("tool_calls") not in (None, []) or delta.get("function_call") is not None
                                    or set(delta) - {"role", "content", "reasoning_content", "reasoning", "tool_calls", "function_call"}):
                                raise GatewayError("CodeArts 返回了暂不支持的非文本内容", 502, "unsupported_response")
                            output = {}
                            for key in ("content", "reasoning_content", "reasoning"):
                                value = delta.get(key)
                                if value is None:
                                    continue
                                if not isinstance(value, str) or (finish is not None and value):
                                    raise ValueError()
                                if value:
                                    target = "reasoning_content" if key == "reasoning" else key
                                    if target in output:
                                        raise ValueError()
                                    output[target] = value
                                    emitted = emitted or (key == "content" and bool(value.strip()))
                            if output:
                                if not role_sent:
                                    output["role"] = "assistant"
                                    role_sent = True
                                yield chunk(output)
                            reason = choice.get("finish_reason")
                            if reason is not None and reason != "":
                                if finish is not None or reason not in ("stop", "length", "content_filter"):
                                    raise ValueError()
                                finish = reason
            if not done or finish is None or not emitted:
                raise GatewayError("CodeArts 聊天流未完整结束或未返回正文", 502, "incomplete_stream")
            terminal = chunk({}, finish)
            if usage is not None:
                terminal["usage"] = usage
            yield terminal
        except httpx.HTTPError:
            raise GatewayError("CodeArts 对话连接中断", 502, "upstream_unavailable") from None
        except (ValueError, TypeError, AttributeError, UnicodeError):
            raise GatewayError("CodeArts 聊天流响应无效", 502, "invalid_stream") from None

    def checkin(self, credential, dry=False):
        return dict(status="skipped", message="CodeArts 每日签到接口尚未验证")
