"""Parsing helpers for mc-loud-proxy credential configuration files."""
from __future__ import annotations

import json

MAX_CREDENTIAL_CONFIG_BYTES = 1024 * 1024


def parse_credential_config(data: bytes) -> dict[str, str]:
    """Return only supported credentials from an mc-loud-proxy config file.

    The config may contain proxy URLs, API keys, and other private settings;
    those fields must never be passed into the provider importer.
    """
    if not isinstance(data, bytes) or len(data) > MAX_CREDENTIAL_CONFIG_BYTES:
        raise ValueError("invalid credential config size")
    try:
        config = json.loads(data.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid credential config") from None
    if not isinstance(config, dict):
        raise ValueError("invalid credential config")

    selected = {}
    for key in ("authorization", "account", "realToken"):
        if key in config:
            if not isinstance(config[key], str):
                raise ValueError("invalid credential fields")
            selected[key] = config[key]
    if "userId" in config:
        if not isinstance(config["userId"], str):
            raise ValueError("invalid credential fields")
        selected["user_id"] = config["userId"]
    if not selected:
        raise ValueError("missing credential fields")
    return selected
