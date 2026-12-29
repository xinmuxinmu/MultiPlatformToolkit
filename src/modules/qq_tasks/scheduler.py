"""QQ 音乐每日调度；同一北京时间日期最多触发一次，手动执行不受限制。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Callable
import uuid

from app.file_io import replace_file
from modules.qq_tasks import core, medal_followup


# 中国标准时间现行规则为 UTC+8，使用标准库即可在没有 tzdata 的 Windows 上运行。
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
DEFAULT_TIME = "09:30"
_TIME_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_LOG = logging.getLogger(__name__)


def validate_config(config: dict) -> None:
    """供保存配置时共用；旧配置未提供定时字段时按关闭、09:30 处理。"""
    if not isinstance(config.get("schedule_enabled", False), bool):
        raise ValueError("schedule_enabled 必须是布尔值")
    if not isinstance(config.get("schedule_followup", True), bool):
        raise ValueError("schedule_followup 必须是布尔值")
    value = config.get("schedule_time", DEFAULT_TIME)
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise ValueError("schedule_time 必须是 24 小时制 HH:MM，例如 09:30")


def _local_now() -> datetime:
    return datetime.now(SHANGHAI)


def _beijing(value: datetime) -> datetime:
    return value.replace(tzinfo=SHANGHAI) if value.tzinfo is None else value.astimezone(SHANGHAI)


def _description(last, today, running):
    if not last or last.get("date") != today:
        return "今日尚未触发，错过设定时间会在应用运行时补跑一次。"
    status = last.get("status")
    if status == "started":
        return "今日定时任务执行中…" if running else "今日已触发，没有保存结束结果，不会重复执行。"
    if status == "different_selection":
        return "今日已按此前账号和歌手选择触发，不会自动重跑。"
    if status not in ("finished", "error"):
        return "今日定时执行结果未确认，请核对日志。不会自动重跑。"
    result = last.get("result") or {}
    label = "定时任务异常结束，" if status == "error" else "定时主任务"
    parts = [f"{label}完成 {result.get('done', 0)} 项，失败 {result.get('fail', 0)} 项，"
             f"跳过 {result.get('skipped', 0)} 项"]
    review = last.get("review") or {}
    state = review.get("status")
    if state == "checking":
        parts.append("正在自动复核勋章")
    elif state in ("stopped", "interrupted"):
        parts.append("复核已停止，未重跑主任务" if state == "stopped" else "复核中断，请核对勋章进度")
    elif state in ("waiting", "finished"):
        if review.get("checks"):
            if review.get("read_errors"):
                parts.append(f"有 {review['read_errors']} 枚勋章未能核对，已保留上次进度")
            else:
                parts.append(f"{review['checked_at'][11:16]} 复核勋章 {review['done']}/{review['total']}，"
                             f"非付费 {review['nonpaid_done']}/{review['nonpaid_total']}")
            if review.get("visits") or review.get("harvested") or review.get("action_errors"):
                parts.append(f"补访 {review['visits']} 项，收获 {review['harvested']} 朵，"
                             f"补做后确认完成 {review['confirmed']} 项")
            if review.get("action_errors"):
                parts.append(f"补做异常 {review['action_errors']} 项，未重试")
        if state == "waiting":
            parts.append(f"下次复核 {review['next_at'][11:16]}（北京时间）")
        else:
            parts.append("今日复核已结束")
    return "。".join(parts) + "。"


class DailyScheduler:
    """到点后补跑当天一次；当天已触发后改时间或重新启用也不重复。

    每轮读取最新配置。未触发时修改时间立即影响当天；已触发后新时间从次日
    起生效。忙时、未登录或所有任务关闭时不占用当天名额，稍后继续检查。
    先持久化日期占位，再启动任务；若进程恰好在两者之间退出，当天保留占位，
    可手动执行补跑，避免重启造成重复动作。
    """

    def __init__(self, *, config_loader: Callable | None = None, task=None,
                 record_dir: Path | None = None, clock: Callable | None = None,
                 interval: float = 20):
        self._config_loader = config_loader or core.load_music
        self._task = task or core.TASK
        self._record_dir = Path(record_dir) if record_dir is not None else core.HOME / "schedule_runs"
        self._clock = clock or _local_now
        self._interval = interval
        self._tick_lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._last_error = ""
        self._checking = None

    def start(self) -> bool:
        with self._lifecycle_lock:
            if self._thread and self._thread.is_alive():
                return False
            event = threading.Event()
            self._stop_event = event
            self._thread = threading.Thread(target=self._loop, args=(event,),
                                            name="qq-music-scheduler", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lifecycle_lock:
            event, thread = self._stop_event, self._thread
            if event:
                event.set()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._lifecycle_lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None
                self._stop_event = None

    def _loop(self, event: threading.Event) -> None:
        while not event.is_set():
            try:
                self.tick()
                self._last_error = ""
            except Exception as exc:  # noqa: BLE001 - 一次错误不能结束每日调度。
                # 不记录异常正文，避免配置或第三方异常带出登录信息。
                self._last_error = type(exc).__name__
                _LOG.warning("QQ 音乐定时检查失败（%s）", self._last_error)
            event.wait(self._interval)

    def _record_path(self, date: str) -> Path:
        return self._record_dir / (date + ".json")

    @staticmethod
    def _read_record(path: Path) -> dict:
        try:
            record = json.loads(path.read_text("utf-8"))
            if isinstance(record, dict):
                if "review" in record:
                    DailyScheduler._validate_review(record)
                return record
        except (OSError, ValueError, KeyError, TypeError):
            pass
        # 即使中途断电导致记录不完整，也不能据此自动重跑当天任务。
        return {"date": path.stem, "status": "unreadable"}

    @staticmethod
    def _validate_review(record):
        """损坏或不完整的记录不能触发网络动作，也不能阻止用户打开设置。"""
        review = record["review"]
        if (not isinstance(review, dict) or not isinstance(record.get("result"), dict)
                or type(review.get("checks")) is not int
                or not 0 <= review["checks"] <= len(medal_followup.CHECK_MINUTES)):
            raise ValueError("复核记录不完整")
        source = record["_source"]
        if not isinstance(source, list) or len(source) != 2 or not all(isinstance(x, str) for x in source):
            raise ValueError("复核来源不完整")
        if review["status"] == "waiting":
            plan = record["_plan"]
            due = datetime.fromisoformat(review["next_at"])
            start = datetime.fromisoformat(record["finished_at"])
            if (due.tzinfo is None or start.tzinfo is None or _beijing(due).date().isoformat() != record["date"]
                    or (due - start) not in [timedelta(minutes=m) for m in medal_followup.CHECK_MINUTES]
                    or not isinstance(plan, dict) or [plan["run_id"], plan["scope"]] != source
                    or not isinstance(plan["targets"], dict) or not plan["targets"]):
                raise ValueError("复核计划不完整")
        if review["checks"] and review["status"] in ("waiting", "finished"):
            if not isinstance(review["checked_at"], str) or any(type(review[key]) is not int for key in (
                    "done", "total", "nonpaid_done", "nonpaid_total", "visits", "harvested", "confirmed",
                    "action_errors", "read_errors")):
                raise ValueError("复核计数不完整")

    @staticmethod
    def _write_record(path: Path, record: dict) -> None:
        temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        try:
            with temp.open("x", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            replace_file(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def _finished(self, path, record, config, run_id, summary):
        """主任务的最终计数单独保留，后续进度不能倒算成主任务成功。"""
        with self._tick_lock:
            now = _beijing(self._clock())
            result = {key: summary[key] for key in ("done", "fail", "skipped")}
            record.update(status="error" if "error" in summary else "finished",
                          finished_at=now.isoformat(), result=result,
                          _source=[run_id, medal_followup.scope(config, run_id)])
            plan = medal_followup.build_plan(config, run_id, summary)
            first = now + timedelta(minutes=medal_followup.CHECK_MINUTES[0])
            if plan and first.date().isoformat() == record["date"]:
                record["_plan"] = plan
                record["review"] = dict(status="waiting", checks=0,
                                        limit=len(medal_followup.CHECK_MINUTES),
                                        next_at=first.isoformat(), **medal_followup.totals(plan))
            self._write_record(path, record)

    def _same_run(self, config, plan):
        run_id = plan["run_id"]
        return (medal_followup.enabled(config) and medal_followup.scope(config, run_id) == plan["scope"]
                and getattr(self._task, "run_id", "") in ("", run_id)
                and core.load_state().get("last_run_id") == run_id)

    def _review(self, path, config, now):
        record = self._read_record(path)
        review = record.get("review") or {}
        if (record.get("date") != now.date().isoformat() or record.get("status") != "finished"
                or review.get("status") != "waiting" or not record.get("_plan")
                or not 0 <= review["checks"] < len(medal_followup.CHECK_MINUTES)
                or (now < datetime.fromisoformat(review["next_at"]) and medal_followup.enabled(config)
                    and medal_followup.scope(config, record["_plan"]["run_id"]) == record["_plan"]["scope"])):
            return
        if not core.OPERATION_LOCK.acquire(blocking=False):
            return
        try:
            if self._task.running:
                return
            # 同一轮只有一个进程能写入。占位后异常退出也不允许重放不确定的动作。
            marker = path.with_suffix(f".review-{review['checks'] + 1}")
            try:
                marker.touch(exist_ok=False)
            except FileExistsError:
                return
            plan = record.pop("_plan")
            review.pop("next_at")
            review.update(status="checking", checks=review["checks"] + 1, checked_at=now.isoformat())
            self._checking = record["date"]
            try:
                self._write_record(path, record)
            except OSError:
                marker.unlink(missing_ok=True)  # 尚未开始复核，无写入时下一轮可安全重试。
                raise

            def current():
                return (not (self._stop_event and self._stop_event.is_set())
                        and _beijing(self._clock()).date() == now.date()
                        and not self._task.running and self._same_run(self._config_loader(), plan))

            try:
                if not self._same_run(config, plan) or not current():
                    review.update(status="stopped")
                else:
                    stats = medal_followup.check(config, plan, current)
                    for key, value in stats.items():
                        review[key] = value if key == "read_errors" else review.get(key, 0) + value
                    review.update(medal_followup.totals(plan), status="finished")
                    completed = _beijing(self._clock())
                    review["checked_at"] = completed.isoformat()
                    record["_medal_at"] = (core.load_state().get("medal") or {}).get("at")
                    if not current():
                        review.update(status="stopped")
                    elif review["read_errors"] or review["nonpaid_done"] < review["nonpaid_total"]:
                        start = datetime.fromisoformat(record["finished_at"])
                        for minutes in medal_followup.CHECK_MINUTES[review["checks"]:]:
                            due = start + timedelta(minutes=minutes)
                            if due > completed and due.date() == now.date():
                                record["_plan"] = plan
                                review.update(status="waiting", next_at=due.isoformat())
                                break
            except Exception:
                review.update(status="interrupted")
                self._write_record(path, record)
                raise
            self._write_record(path, record)
        finally:
            self._checking = None
            core.OPERATION_LOCK.release()

    def tick(self, now: datetime | None = None) -> bool:
        """返回本次是否启动了主任务。后续复核仅处理已有计划，绝不重新启动主任务。"""
        if not self._tick_lock.acquire(blocking=False):
            return False
        try:
            config = deepcopy(self._config_loader())
            validate_config(config)
            current = _beijing(now or self._clock())
            date = current.date().isoformat()
            path = self._record_path(date)
            if self._task.running:
                return False
            if path.exists():
                self._review(path, config, current)
                return False
            if not config.get("schedule_enabled", False) or not config.get("cookie"):
                return False
            if not any(config.get(key, True) for key in
                       ("sign_enable", "medal_enable", "card_pool_enable", "moneytree_enable")):
                return False
            hhmm = config.get("schedule_time", DEFAULT_TIME)
            if current.strftime("%H:%M") < hhmm:
                return False
            self._record_dir.mkdir(parents=True, exist_ok=True)
            record = {"date": date, "timezone": "Asia/Shanghai", "scheduled_time": hhmm,
                      "claimed_at": current.isoformat(), "status": "claimed"}
            try:
                # 独占创建也保护多个应用进程同时检查同一天的情况。
                handle = path.open("x", encoding="utf-8")
            except FileExistsError:
                return False
            try:
                with handle:
                    json.dump(record, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
            except Exception:
                path.unlink(missing_ok=True)  # 尚未调用 start，可以安全重试。
                raise
            try:
                if hasattr(self._task, "start_scheduled"):
                    started = self._task.start_scheduled(
                        config, lambda run_id, summary: self._finished(path, record, config, run_id, summary))
                else:
                    started = self._task.start()
            except Exception as exc:
                # start 抛错时可能已启动线程，保留占位，避免不确定状态下重跑。
                record.update(status="start_error", error=type(exc).__name__)
                self._write_record(path, record)
                raise
            if not started:
                path.unlink(missing_ok=True)  # 与手动执行竞争失败，空闲后再检查。
                return False
            if record["status"] == "claimed":
                record["status"] = "started"
            record["started_at"] = current.isoformat()
            self._write_record(path, record)
            return True
        finally:
            self._tick_lock.release()

    def snapshot(self) -> dict:
        config = self._config_loader()
        with self._lifecycle_lock:
            active = bool(self._thread and self._thread.is_alive())
        files = sorted(self._record_dir.glob("????-??-??.json"), reverse=True)
        last = self._read_record(files[0]) if files else None
        today = _beijing(self._clock()).date().isoformat()
        progress = None
        if last:
            plan = last.pop("_plan", None)
            source = last.pop("_source", None)
            medal_at = last.pop("_medal_at", None)
            if source and (not isinstance(source, list) or len(source) != 2
                           or medal_followup.scope(config, source[0]) != source[1]):
                last = {"date": last.get("date"), "status": "different_selection"}
            review = last.get("review") or {}
            if review.get("status") == "checking" and self._checking != today:
                # 其他进程或上次退出前已占位，不能把未确认的工作一直显示成运行中。
                review.update(status="interrupted")
            if review.get("status") == "waiting":
                if last.get("date") != today:
                    review.update(status="expired")
                elif files[0].with_suffix(f".review-{review['checks'] + 1}").exists():
                    review.update(status="interrupted")
                elif not plan or not self._same_run(config, plan):
                    review.update(status="stopped")
                if review["status"] != "waiting":
                    review.pop("next_at", None)
            if (source and last.get("date") == today and review.get("status") in ("waiting", "finished")
                    and review.get("checks") and not review.get("read_errors") and medal_at is not None):
                cached = core.load_state()
                if (cached.get("last_run_id") == source[0] and not self._task.running
                        and (cached.get("medal") or {}).get("at") == medal_at):
                    progress = {key: review[key] for key in ("done", "total", "checked_at")}
        return {"enabled": config.get("schedule_enabled", False),
                "time": config.get("schedule_time", DEFAULT_TIME), "timezone": "Asia/Shanghai",
                "active": active, "last_trigger": last, "progress": progress, "today": today,
                "message": _description(last, today, self._task.running),
                "last_error": self._last_error}


_SCHEDULER = DailyScheduler()


def start_scheduler() -> bool:
    return _SCHEDULER.start()


def stop_scheduler() -> None:
    _SCHEDULER.stop()


def snapshot() -> dict:
    return _SCHEDULER.snapshot()
