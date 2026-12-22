"""每个任务的「一键执行」开关持久化。

所有任务默认开启（保持旧版一键执行会跑全部已配置任务的行为）；用户在某个任务
左上角把开关关掉后，一键执行任务会跳过该任务，但单独点该任务的「启动 / 执行任务」
仍然可以手动运行。
"""
from __future__ import annotations

import json
import os
import threading

from app.paths import DATA_ROOT

SWITCHES_PATH = DATA_ROOT / "task_switches.json"
_lock = threading.RLock()


def load_switches() -> dict:
    try:
        if SWITCHES_PATH.exists():
            data = json.loads(SWITCHES_PATH.read_text("utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def is_task_enabled(group: str, key: str, default: bool = True) -> bool:
    data = load_switches()
    group_data = data.get(str(group))
    if not isinstance(group_data, dict):
        return bool(default)
    value = group_data.get(str(key), default)
    return value if isinstance(value, bool) else bool(default)


def set_task_enabled(group: str, key: str, enabled: bool) -> None:
    with _lock:
        data = load_switches()
        group_data = data.get(str(group))
        if not isinstance(group_data, dict):
            group_data = {}
        group_data[str(key)] = bool(enabled)
        data[str(group)] = group_data
        try:
            SWITCHES_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = SWITCHES_PATH.with_suffix(SWITCHES_PATH.suffix + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, SWITCHES_PATH)
        except OSError:
            pass


def enabled_keys(group: str, keys) -> list[str]:
    return [key for key in keys if is_task_enabled(group, key)]


def enabled_map(group: str, keys) -> dict[str, bool]:
    return {key: is_task_enabled(group, key) for key in keys}