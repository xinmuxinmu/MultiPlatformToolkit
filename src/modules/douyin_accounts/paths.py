"""Shared Douyin account store paths.

The account store lives in ``data/douyin_chat`` (``DOUYIN_CHAT_DATA_DIR``) so
existing accounts, browser profiles and cookie backups stay where they were
after the chat-record modules were removed.
"""
import os

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# 统一应用通过环境变量把数据目录指向 data/douyin_chat；独立运行时沿用 <repo>/modules/douyin_chat/data。
DATA_DIR = os.path.abspath(
    os.environ.get("DOUYIN_CHAT_DATA_DIR") or os.path.join(_REPO_ROOT, "modules", "douyin_chat", "data")
)

# Config stays global: panel_config.json 里的 password_hash 仍用于本机解锁账号登录。
CONFIG_PATH = os.path.join(DATA_DIR, "panel_config.json")

# Legacy single-account browser profile; migrated into ACCOUNTS_DIR on first use.
BROWSER_PROFILE = os.path.join(DATA_DIR, "browser_profile")

# Multi-account root: ACCOUNTS_DIR/<id>/{browser_profile, cookies_backup.json, ...}.
# The registry (active pointer + per-account meta) lives in ACCOUNTS_DIR/index.json.
ACCOUNTS_DIR = os.path.join(DATA_DIR, "accounts")

# 共享浏览器的 CDP 调试端口。火花「初始化」与账号扫码登录共用同一个浏览器窗口。
SHARED_BROWSER_CDP_PORT = 9341


def invalidate_active_cache() -> None:
    """Kept for callers that mutate account state; the store reads index.json directly."""
    return None