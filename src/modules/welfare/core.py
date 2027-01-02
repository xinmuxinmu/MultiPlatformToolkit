"""福利签到 · 公共调度层。

- 平台适配器放在同目录的独立模块里（kkidc / gpt456 / rainyun / bing_rewards /
  cmcc / kugou_elder / kugou_youth / kugou_withdraw / netease_yunbei / telecom / kuaishou）。
- 每个适配器提供 NAME / GROUP / DESCRIPTION / ADS_REMOVED / FIELDS / DEFAULTS，
  以及 run(config, log) -> dict；可选 status(config, log) -> dict 只读刷新状态。
- 本文件只负责：配置读写（密钥字段回显时清空）、任务线程与日志、状态缓存。
"""
from __future__ import annotations

import importlib
import json
import threading
import time
from datetime import datetime
from pathlib import Path

from app.paths import DATA_ROOT

VERSION = "1.0.0"
APP_ID = "welfare"

HOME = DATA_ROOT / "welfare"
HOME.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = HOME / "config.json"
STATE_PATH = HOME / "state.json"

PLATFORM_IDS = [
    "kkidc",
    "gpt456",
    "rainyun",
    "bing_rewards",
    "cmcc",
    "kugou_elder",
    "kugou_youth",
    "kugou_withdraw",
    "netease_yunbei",
    "telecom",
    "kuaishou",
]

_lock = threading.RLock()
_modules: dict[str, object] = {}


class WelfareError(Exception):
    pass


class BusyError(WelfareError):
    pass


def adapter(platform: str):
    if platform not in PLATFORM_IDS:
        raise WelfareError(f"未知平台：{platform}")
    with _lock:
        mod = _modules.get(platform)
        if mod is None:
            mod = importlib.import_module(f"modules.welfare.{platform}")
            _modules[platform] = mod
        return mod


def _read_json(path: Path) -> dict:
    try:
        if path.exists():
            data = json.loads(path.read_text("utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _write_json(path: Path, data: dict) -> None:
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    # 独立临时文件名 + 重试：Windows 上杀毒/索引器短时占用目标文件时 os.replace 可能报 PermissionError
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    last_exc: Exception | None = None
    for attempt in range(8):
        try:
            tmp.write_text(payload, "utf-8")
            tmp.replace(path)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.03 * (attempt + 1))
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    if last_exc is not None:
        raise last_exc


def defaults(platform: str) -> dict:
    mod = adapter(platform)
    out = {}
    for field in getattr(mod, "FIELDS", []):
        out[field["key"]] = field.get("default", "")
    return out


def load_config(platform: str) -> dict:
    cfg = defaults(platform)
    saved = _read_json(CONFIG_PATH).get(platform)
    if isinstance(saved, dict):
        for key in cfg:
            if key in saved:
                cfg[key] = saved[key]
    return cfg


def public_config(platform: str) -> dict:
    """密钥字段不回传明文，只回传是否已保存。"""
    mod = adapter(platform)
    cfg = load_config(platform)
    out = dict(cfg)
    for field in getattr(mod, "FIELDS", []):
        if field.get("secret"):
            value = str(cfg.get(field["key"]) or "")
            out[field["key"]] = ""
            out["has_" + field["key"]] = bool(value.strip())
    return out


def save_config(platform: str, values: dict) -> dict:
    # 读、合并与写入共用锁，避免扫码授权被同时保存的旧快照覆盖。
    with _lock:
        return _save_config_locked(platform, values)


def _save_config_locked(platform: str, values: dict) -> dict:
    mod = adapter(platform)
    cfg = load_config(platform)
    fields = {field["key"]: field for field in getattr(mod, "FIELDS", [])}
    for key, value in (values or {}).items():
        if key not in fields:
            continue
        field = fields[key]
        if field.get("secret") and not str(value or "").strip():
            continue  # 留空 = 保留原值
        if field.get("type") == "bool":
            cfg[key] = bool(value)
        elif field.get("type") == "int":
            try:
                cfg[key] = int(value)
            except (TypeError, ValueError):
                cfg[key] = field.get("default", 0)
        else:
            cfg[key] = str(value if value is not None else "").strip() if field.get("trim", True) else str(value or "")
    with _lock:
        data = _read_json(CONFIG_PATH)
        data[platform] = cfg
        _write_json(CONFIG_PATH, data)
    return public_config(platform)


def load_state(platform: str) -> dict:
    saved = _read_json(STATE_PATH).get(platform)
    return saved if isinstance(saved, dict) else {}


def save_state(platform: str, state: dict) -> None:
    with _lock:
        data = _read_json(STATE_PATH)
        data[platform] = state
        _write_json(STATE_PATH, data)


def platforms() -> list[dict]:
    items = []
    for pid in PLATFORM_IDS:
        mod = adapter(pid)
        items.append({
            "id": pid,
            "name": getattr(mod, "NAME", pid),
            "group": getattr(mod, "GROUP", ""),
            "description": getattr(mod, "DESCRIPTION", ""),
            "run_label": getattr(mod, "RUN_LABEL", "执行任务"),
            "ads_removed": list(getattr(mod, "ADS_REMOVED", [])),
            "notes": list(getattr(mod, "NOTES", [])),
            "fields": getattr(mod, "FIELDS", []),
            # 是否已保存凭据、当前是否在运行：供桌面端「一键签到」判断是否参与。
            "configured": has_credentials(pid),
            "running": bool(TASKS[pid].running),
            "supported_stop": bool(getattr(mod, "SUPPORTS_STOP", False)),
        })
    return items


class Task:
    """单个平台的任务线程与日志缓冲。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.execution_lock = threading.Lock()
        self.running = False
        self.done = False
        self.logs: list[dict] = []
        self.seq = 0
        self.summary: dict = {}
        self.started_at = ""
        self.finished_at = ""
        self.stop_event = threading.Event()
        self.supported_stop = False
        self.runtime = {"phase": "idle", "message": "", "waiting": False, "next_open": ""}

    def progress(self, values: dict) -> None:
        with self.lock:
            for key in ("phase", "message", "waiting", "next_open"):
                if key in values:
                    self.runtime[key] = values[key]

    def stop(self) -> bool:
        with self.lock:
            if not self.running or not self.supported_stop:
                return False
            self.stop_event.set()
            self.runtime.update(phase="stopping", message="正在停止后台守候，等待已发请求返回", waiting=False)
        return True

    def log(self, message: str) -> None:
        with self.lock:
            self.seq += 1
            self.logs.append({
                "id": self.seq,
                "time": datetime.now().strftime("%H:%M:%S"),
                "message": str(message),
            })
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]
        if self._print is not None:
            try:
                self._print(str(message))
            except Exception:
                pass

    _print = None

    def start(self, platform: str, config: dict, printer=None) -> bool:
        mod = adapter(platform)
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.done = False
            self.summary = {}
            self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.finished_at = ""
            self._print = printer
            self.stop_event.clear()
            self.supported_stop = bool(getattr(mod, "SUPPORTS_STOP", False))
            self.runtime = {"phase": "preparing", "message": "正在准备", "waiting": False, "next_open": ""}

        def worker():
            result: dict = {}
            before = self.seq
            try:
                kwargs = ({"stop_event": self.stop_event, "progress": self.progress}
                          if self.supported_stop else {})
                with self.execution_lock:
                    result = mod.run(json.loads(json.dumps(config)), self.log, **kwargs) or {}
                if not isinstance(result, dict):
                    result = {"ok": True, "summary": str(result)}
            except Exception as exc:  # noqa: BLE001
                self.log(f"执行异常：{exc}")
                result = {"ok": False, "summary": "执行异常", "error": str(exc)}
            result.setdefault("ok", False)
            phase = result.get("phase") or ("stopped" if self.stop_event.is_set() else
                                               "completed" if result["ok"] else "failed")
            self.progress({"phase": phase, "message": result.get("summary", ""),
                           "waiting": False, "next_open": result.get("next_open", "")})
            result["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with self.lock:
                # 适配器一条日志都没打就返回（如未配置账号 / Cookie）：把原因写进日志区，别让界面空白
                if self.seq == before:
                    text = str(result.get("summary") or "")
                    error = str(result.get("error") or "")
                    if not text:
                        text = "执行完成" if result.get("ok") else "执行失败"
                    if error and error not in text:
                        text = f"{text}：{error}"
                    self.log(text)
                self.summary = result
                self.finished_at = result["finished_at"]
            try:
                save_state(platform, {"kind": "run", **result})
            except Exception:
                pass
            with self.lock:
                # done 放在状态落盘之后，轮询方看到 done 时数据已完整写入
                self.running = False
                self.done = True
                self._print = None

        threading.Thread(target=worker, name=f"welfare-{platform}", daemon=True).start()
        return True

    def snapshot(self, since: int = 0) -> dict:
        with self.lock:
            return {
                "logs": [x for x in self.logs if x["id"] > since],
                "running": self.running,
                "done": self.done,
                "summary": self.summary,
                "seq": self.seq,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "supported_stop": self.supported_stop,
                **self.runtime,
            }


TASKS: dict[str, Task] = {pid: Task() for pid in PLATFORM_IDS}
_refresh_lock = threading.Lock()


def task(platform: str) -> Task:
    adapter(platform)  # 校验平台
    return TASKS[platform]


def start(platform: str, printer=None) -> bool:
    return task(platform).start(platform, load_config(platform), printer)


def stop(platform: str) -> bool:
    return task(platform).stop()


def stop_all() -> None:
    for t in TASKS.values():
        t.stop()


def has_credentials(platform: str) -> bool:
    """平台上至少保存了一项凭据（secret 字段非空，与 public_config 的 has_* 一致）。"""
    mod = adapter(platform)
    cfg = load_config(platform)
    credential_check = getattr(mod, "has_credentials", None)
    if callable(credential_check):
        return bool(credential_check(cfg))
    return any(str(cfg.get(field["key"]) or "").strip()
               for field in getattr(mod, "FIELDS", []) if field.get("secret"))


def start_all(platforms: list[str] | None = None) -> dict:
    """一键执行：启动指定平台（None 表示全部平台）中已保存凭据的；未配置的跳过，正在运行的不重复启动。"""
    if platforms is None:
        targets = list(PLATFORM_IDS)
    else:
        targets = []
        for pid in platforms or []:
            pid = str(pid)
            if pid in PLATFORM_IDS and pid not in targets:
                targets.append(pid)
    started: list[str] = []
    skipped: list[str] = []
    running: list[str] = []
    for pid in targets:
        if TASKS[pid].running:
            running.append(pid)
        elif not has_credentials(pid):
            skipped.append(pid)
        elif TASKS[pid].start(pid, load_config(pid)):
            started.append(pid)
        else:
            running.append(pid)
    return {"started": started, "skipped": skipped, "running": running}


def refresh(platform: str) -> dict:
    """只读刷新平台状态（不领奖、不签到）。"""
    mod = adapter(platform)
    status_fn = getattr(mod, "status", None)
    if status_fn is None:
        raise WelfareError("该平台暂不支持只读刷新状态")
    t = task(platform)
    if t.running:
        if getattr(mod, "SUPPORTS_STOP", False):
            snap = t.snapshot()
            runtime = {key: snap[key] for key in ("phase", "message", "waiting", "next_open")}
            return {"ok": True, "state": {**load_state(platform), **runtime, "running": True},
                    "logs": [], "cached": True, "refresh_deferred": True,
                    "message": "后台守候仍在运行，显示最近查询和实时守候状态"}
        raise BusyError("任务正在执行，等它结束后再刷新")
    if not t.execution_lock.acquire(blocking=False):
        raise BusyError("该平台正在执行或刷新，稍等一下")
    if not _refresh_lock.acquire(blocking=False):
        t.execution_lock.release()
        raise BusyError("正在刷新，稍等一下")
    try:
        logs: list[str] = []
        state = status_fn(load_config(platform), logs.append) or {}
        prev = load_state(platform)
        merged = {**prev, **state, "kind": "status", "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        save_state(platform, merged)
        return {"ok": True, "state": merged, "logs": logs}
    finally:
        _refresh_lock.release()
        t.execution_lock.release()


def state(platform: str) -> dict:
    mod = adapter(platform)
    from . import login as login_module
    t = task(platform)
    snap = t.snapshot()
    return {
        "platform": platform,
        "version": VERSION,
        "platforms": platforms(),
        "fields": getattr(mod, "FIELDS", []),
        "config": public_config(platform),
        "cached": load_state(platform),
        "login": login_module.info(platform),
        "supports_status": callable(getattr(mod, "status", None)),
        "supported_stop": bool(getattr(mod, "SUPPORTS_STOP", False)),
        **{key: snap[key] for key in ("phase", "message", "waiting", "next_open")},
        "running": t.running,
        "done": t.done,
        "summary": t.summary,
        "seq": t.seq,
        "config_path": str(CONFIG_PATH),
    }
