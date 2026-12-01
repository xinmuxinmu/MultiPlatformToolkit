"""Validated client defaults for text adapters with fixed upstream settings."""
from __future__ import annotations

import math
import re

from .base import GatewayError


IGNORED_GENERATION_PARAMETERS = (
    "frequency_penalty", "max_completion_tokens", "max_tokens",
    "presence_penalty", "seed", "temperature", "top_p",
)
_DEFAULT_FIELDS = frozenset({
    "tools", "functions", "tool_choice", "function_call", "parallel_tool_calls",
    "stop", "response_format", "logprobs", "stream_options",
})


def ignored_parameters(payload):
    if not isinstance(payload, dict):
        return []
    return [field for field in IGNORED_GENERATION_PARAMETERS if payload.get(field) is not None]


def validate_client_options(payload, provider_name, allowed_fields, *, allow_unknown_null=False):
    """Accept inert defaults and validated hints without modifying the request.

    Callers construct their vendor payload explicitly; generation hints remain
    upstream defaults and are disclosed by the gateway's response header.
    """
    if not isinstance(payload, dict):
        raise GatewayError("聊天请求必须是对象", 400, "invalid_request")
    for field in ("tools", "functions"):
        if payload.get(field) is not None and payload[field] != []:
            raise GatewayError(f"{provider_name}暂不支持工具调用（{field}）", 400, "unsupported_parameter")
    for field in ("tool_choice", "function_call"):
        if payload.get(field) is not None and payload[field] != "none":
            raise GatewayError(f"{provider_name}暂不支持工具调用（{field}）", 400, "unsupported_parameter")
    for field in ("parallel_tool_calls", "logprobs"):
        if payload.get(field) is not None and payload[field] is not False:
            raise GatewayError(f"{provider_name}暂不支持参数 {field}", 400, "unsupported_parameter")
    if payload.get("stop") is not None and payload["stop"] != []:
        raise GatewayError(f"{provider_name}暂不支持非空 stop 停止词", 400, "unsupported_parameter")
    if payload.get("response_format") is not None and payload["response_format"] != {"type": "text"}:
        raise GatewayError(f"{provider_name}暂不支持所请求的 response_format", 400, "unsupported_parameter")
    allowed = set(allowed_fields) | _DEFAULT_FIELDS | set(IGNORED_GENERATION_PARAMETERS)
    unknown = [key for key, value in payload.items()
               if key not in allowed and not (allow_unknown_null and value is None)]
    if unknown:
        names = sorted({key if isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key)
                        else "invalid_field" for key in unknown})
        fields = "、".join(names[:8]) + ("等" if len(names) > 8 else "")
        raise GatewayError(f"{provider_name}不支持生成参数：{fields}", 400, "unsupported_parameter")
    ranges = {"temperature": (0, 2), "top_p": (0, 1),
              "frequency_penalty": (-2, 2), "presence_penalty": (-2, 2)}
    for field in IGNORED_GENERATION_PARAMETERS:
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
            raise GatewayError(f"{provider_name}参数 {field} 的类型或范围无效", 400, "unsupported_parameter")
    options = payload.get("stream_options")
    if options is not None and (not isinstance(options, dict) or set(options) - {"include_usage"}
                                or ("include_usage" in options and not isinstance(options["include_usage"], bool))):
        raise GatewayError(f"{provider_name}的 stream_options 格式无效", 400, "unsupported_parameter")
