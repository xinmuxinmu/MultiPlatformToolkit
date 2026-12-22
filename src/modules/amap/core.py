"""Built-in Amap login, account-bound activity state and verified automation."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from app.paths import DATA_ROOT
from .activity import (ActivityClient, AmapError, BUILTIN_ACTIVITY_ID,
                       BUILTIN_ACTIVITY_NAME, SHANGHAI, builtin_context, now)
from .login import LoginClient

HOME = DATA_ROOT / "amap"
MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_SCHEDULE_ATTEMPTS = 3
SCHEDULE_RETRY_DELAY = timedelta(minutes=5)
REFERENCE_TASKS = (
    ("review_coupon", "写真实评价 领10元打车券"),
    ("follow_creator", "关注探店达人 种草好去处"),
    ("place_checkin", "完成新地点打卡"),
    ("answer_question", "参加互助问答"),
    ("place_review", "完成地点评论并过审"),
    ("place_photo", "地点图片上传"),
)


class BusyError(AmapError):
    pass


class ActivityReadError(AmapError):
    pass


def _settings(value):
    if (not isinstance(value, dict) or set(value) != {"enabled", "time"}
            or type(value["enabled"]) is not bool or not isinstance(value["time"], str)
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value["time"])):
        raise AmapError("自动化设置须包含开关和有效的北京时间 HH:MM。")
    return dict(value)


def _default():
    return {"version": 3, "activity_id": BUILTIN_ACTIVITY_ID, "activity": {},
            "account_key": "", "automation": {"settings": {"enabled": False, "time": "09:30"},
            "last_schedule_date": "",
            "schedule_retry": {"date": "", "attempts": 0, "not_before": ""},
            "message": "尚未检查奖励。", "logs": [], "results": []}}


def _local_time(value=None):
    value = value or datetime.now(SHANGHAI)
    return value.replace(tzinfo=SHANGHAI) if value.tzinfo is None else value.astimezone(SHANGHAI)


def _schedule_retry(value):
    if (not isinstance(value, dict) or set(value) != {"date", "attempts", "not_before"}
            or type(value["attempts"]) is not int
            or not 0 <= value["attempts"] <= MAX_SCHEDULE_ATTEMPTS
            or not isinstance(value["date"], str) or not isinstance(value["not_before"], str)):
        raise ValueError
    if value["date"]:
        datetime.strptime(value["date"], "%Y-%m-%d")
    elif value["attempts"] or value["not_before"]:
        raise ValueError
    if value["not_before"]:
        retry_at = datetime.fromisoformat(value["not_before"])
        if retry_at.tzinfo is None or retry_at.astimezone(SHANGHAI).date().isoformat() != value["date"]:
            raise ValueError
    return dict(value)


class AmapService:
    def __init__(self, home=None, *, client=None, login=None):
        self.path = Path(home if home is not None else HOME) / "state.json"
        self.client = client if client is not None else ActivityClient()
        self.login = login if login is not None else LoginClient(self.path.parent)
        self.lock = threading.Lock()
        self._guard = threading.RLock()
        self._connection = {"is_login": False, "profile": {}, "verified_at": ""}
        self._running = False
        self._worker = None

    @contextmanager
    def _operation(self):
        if not self.lock.acquire(blocking=False):
            raise BusyError("高德资料正在处理，请稍后重试。")
        try:
            yield
        finally:
            self.lock.release()

    def _load(self):
        try:
            # On Windows an open reader can otherwise block atomic replacement.
            with self._guard:
                with self.path.open("rb") as source:
                    raw = source.read(MAX_STATE_BYTES + 1)
            if len(raw) > MAX_STATE_BYTES:
                raise ValueError
            saved = json.loads(raw)
            if (not isinstance(saved, dict) or type(saved.get("version")) is not int
                    or saved["version"] not in (1, 2, 3)
                    or not isinstance(saved.get("activity", {}), dict)):
                raise ValueError
            state = _default()
            old_context = saved.get("context")
            same = (isinstance(old_context, dict) and old_context.get("act_id") == BUILTIN_ACTIVITY_ID
                    if saved["version"] == 1 else saved.get("activity_id") == BUILTIN_ACTIVITY_ID)
            if same:
                state["activity"] = saved.get("activity", {})
            if saved["version"] == 3:
                key = saved.get("account_key", "")
                if not isinstance(key, str) or (key and not re.fullmatch(r"[a-f0-9]{64}", key)):
                    raise ValueError
                state["account_key"] = key
                automation = saved.get("automation")
                if not isinstance(automation, dict):
                    raise ValueError
                state["automation"]["settings"] = _settings(automation.get("settings"))
                if "schedule_retry" in automation:
                    state["automation"]["schedule_retry"] = _schedule_retry(automation["schedule_retry"])
                for field in ("message", "last_schedule_date"):
                    if isinstance(automation.get(field), str):
                        state["automation"][field] = automation[field][:200]
                for field in ("logs", "results"):
                    if isinstance(automation.get(field), list):
                        state["automation"][field] = automation[field][-200:]
            return state
        except FileNotFoundError:
            return _default()
        except (OSError, ValueError, UnicodeError, RecursionError):
            raise AmapError("无法读取高德本地记录，请检查数据文件。") from None

    def _save(self, state):
        temp_path = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".amap-", suffix=".tmp", delete=False) as target:
                temp_path = Path(target.name)
                json.dump(state, target, ensure_ascii=False, indent=2, allow_nan=False)
                target.flush()
                os.fsync(target.fileno())
            with self._guard:
                for attempt in range(5):
                    try:
                        os.replace(temp_path, self.path)
                        break
                    except PermissionError as error:
                        # Windows scanners can briefly hold the destination open.
                        if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 4:
                            raise
                        time.sleep(0.05 * (attempt + 1))
        except (OSError, ValueError):
            raise AmapError("无法保存高德本地记录，请检查数据目录。") from None
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _view(self, state):
        with self._guard:
            connection, running = deepcopy(self._connection), self._running
        activity = deepcopy(state.get("activity", {}))
        if state.get("account_key") and connection.get("is_login") is not True and activity:
            activity.update(stale=True, error="账号尚未重新校验，以下为历史活动记录。")
        execution = activity.pop("_execution", {})
        fresh = not activity.get("stale") and not activity.get("error")
        ugc = (connection.get("is_login") is True and activity.get("is_login") is True
               and activity.get("credential_mode") == "authenticated" and fresh)
        can_execute = ugc and execution.get("can_claim_parent") is True
        review_title = REFERENCE_TASKS[0][1]
        matched_activity = None
        if (fresh and activity.get("is_login") is True
                and activity.get("task_data_available") is True
                and activity.get("task_name") == review_title):
            source_tasks = activity.get("tasks")
            if (isinstance(source_tasks, list) and source_tasks
                    and isinstance(source_tasks[0], dict)):
                matched_activity = source_tasks[0]
        connection.update(label="高德网页登录：" + ("已登录" if connection["is_login"] else "未登录"),
                          ugc_verified=ugc, daren_verified=False)
        if ugc:
            connection["message"] = (
                "网页账号和写评活动身份已核验；已同步“写真实评价”进度，其余五项尚未接入。"
                if matched_activity is not None else
                "网页账号和当前独立 UGC 活动身份已核验；尚未连接完整达人任务中心。")
        elif connection["is_login"]:
            connection["message"] = "高德网页账号已登录；当前活动尚未认可个人任务身份，达人任务进度未同步。"
        else:
            connection["message"] = ("已保存本机加密会话，请校验登录或刷新任务。" if self.login.has_session()
                                     else "请用高德 App 扫码登录，然后刷新任务；日常使用无需抓包文件。")
        tasks = []
        for key, title in REFERENCE_TASKS:
            if key == "review_coupon" and matched_activity is not None:
                tasks.append({
                    "id": key, "title": title,
                    "progress": deepcopy(matched_activity.get("progress")),
                    "status": str(matched_activity.get("status") or "状态未知"),
                    "source": "official_activity",
                    "reason": "已匹配官方写评活动的任务名称；仅同步个人进度，自动写评价尚未支持。",
                    "can_execute": False})
                continue
            reason = "截图参考，尚未取得该任务的官方个人进度与执行方式。"
            if key == "review_coupon" and (activity.get("stale") or activity.get("error")):
                reason = "当前官方写评活动记录已过期，请刷新后同步该任务进度。"
            tasks.append({"id": key, "title": title, "progress": None,
                          "status": "未同步", "source": "screenshot_reference",
                          "reason": reason, "can_execute": False})
        automation = deepcopy(state["automation"])
        automation.pop("last_schedule_date", None)
        automation["retry_at"] = automation.pop("schedule_retry")["not_before"]
        automation["running"] = running
        accounts = (self.login.accounts() if hasattr(self.login, "accounts")
                    else {"active_id": "", "accounts": []})
        return {"ok": True, "connection": connection,
                "accounts": accounts,
                "tasks": tasks,
                "activity": activity, "automation": automation,
                "integration": {"mode": "builtin", "capture_required": False,
                                "activity_name": BUILTIN_ACTIVITY_NAME, "account_login_available": True},
                "capabilities": {"activity_read": True, "automatic_task_execution": can_execute,
                                 "reward_check_available": bool(self.login.has_session()) and not running,
                                 "account_login": True}}

    def state(self):
        """Local only: no external requests and no directories created."""
        return self._view(self._load())

    def list_accounts(self):
        accounts = (self.login.accounts() if hasattr(self.login, "accounts")
                    else {"active_id": "", "accounts": []})
        return {"ok": True, **accounts}

    def _bind(self, state, identity, public):
        key = identity["account_key"] if identity else ""
        if state["account_key"] != key:
            state["activity"] = {}
            state["automation"].update(message="账号已变化，请刷新当前账号的任务。",
                                       logs=[], results=[], last_schedule_date="",
                                       schedule_retry={"date": "", "attempts": 0, "not_before": ""})
        state["account_key"] = key
        profile = public.get("profile") or {}
        profile = {k: profile[k][:100] for k in ("nickname", "mobile")
                   if isinstance(profile.get(k), str)}
        with self._guard:
            self._connection = {"is_login": identity is not None, "profile": profile if identity else {},
                                "verified_at": public.get("verified_at", "") if identity else ""}

    def _identity(self, state):
        public = self.login.check() if self.login.has_session() else {"is_login": False}
        identity = self.login.session_material() if public.get("is_login") is True else None
        self._bind(state, identity, public)
        return identity

    def _read(self, state, identity):
        try:
            activity = (self.client.read(builtin_context(), identity=identity) if identity
                        else self.client.read(builtin_context()))
        except AmapError:
            if state.get("activity"):
                state["activity"].update(stale=True, error="本次刷新失败，保留上次读取记录。")
                self._save(state)
            raise ActivityReadError("官方活动资料刷新失败，未更新个人任务进度。") from None
        state["activity"] = activity
        return activity

    def refresh(self):
        with self._operation():
            state = self._load()
            try:
                identity = self._identity(state)
            except AmapError:
                with self._guard:
                    self._connection = {"is_login": False, "profile": {}}
                if state["activity"]:
                    state["activity"].update(stale=True, error="账号校验失败，当前个人进度未核验。")
                    self._save(state)
                raise AmapError("高德账号校验失败，请稍后重试或重新扫码。") from None
            # Persist account invalidation even if the following remote read fails.
            if self.path.exists() or identity:
                self._save(state)
            self._read(state, identity)
            self._save(state)
            return self._view(state)

    check_login = refresh

    def login_start(self):
        with self._operation():
            return self.login.start()

    def login_poll(self, login_id):
        with self._operation():
            result = self.login.poll(login_id)
            if result.get("stage") == "connected":
                state = self._load()
                self._bind(state, self.login.session_material(), result)
                self._save(state)
            return result

    def login_cancel(self, login_id):
        # Cancellation remains usable while an old remote poll is in flight.
        return self.login.cancel(login_id)

    def logout(self):
        with self._operation():
            self.login.clear()
            state = self._load()
            self._bind(state, None, {})
            state["activity"] = {}
            state["automation"].update(logs=[], results=[], message="已退出登录，自动执行将等待重新登录。")
            self._save(state)
            return self._view(state)

    def activate_account(self, account_id):
        with self._operation():
            self.login.activate_account(account_id)
            state = self._load()
            self._bind(state, None, {})
            self._save(state)
            return self._view(state)

    def remove_account(self, account_id):
        with self._operation():
            result = self.login.remove_account(account_id)
            state = self._load()
            if result.get("removed_active"):
                self._bind(state, None, {})
                self._save(state)
            return self._view(state)

    def configure_automation(self, value):
        value = _settings(value)
        with self._operation():
            state = self._load()
            state["automation"]["settings"] = value
            self._save(state)
            return self._view(state)

    def _log(self, state, message):
        rows = state["automation"]["logs"]
        rows.append({"time": now(), "message": message})
        del rows[:-200]
        self._save(state)

    def run(self, *, wait=False, scheduled_date=None, scheduled_at=None):
        if not self.lock.acquire(blocking=False):
            raise BusyError("高德资料正在处理，请稍后重试。")
        handed_off = False
        try:
            state = self._load()
            if not self.login.has_session():
                raise AmapError("请先扫码登录高德账号。")
            schedule_attempt = None
            if scheduled_date:
                if state["automation"]["last_schedule_date"] == scheduled_date:
                    return self._view(state)
                retry = state["automation"]["schedule_retry"]
                attempts = retry["attempts"] if retry["date"] == scheduled_date else 0
                if attempts >= MAX_SCHEDULE_ATTEMPTS:
                    return self._view(state)
                schedule_attempt = {"date": scheduled_date, "attempts": attempts + 1, "not_before": ""}
                state["automation"]["schedule_retry"] = schedule_attempt
                state["automation"]["last_schedule_date"] = scheduled_date
            state["automation"].update(message="正在校验账号并检查可领取奖励…", logs=[], results=[])
            self._save(state)
            with self._guard:
                self._running = True
            if wait:
                handed_off = True
                self._execute_locked(state, schedule_attempt=schedule_attempt, scheduled_at=scheduled_at)
                return self.state()
            worker = threading.Thread(target=self._execute_locked, args=(state,),
                                      kwargs={"schedule_attempt": schedule_attempt, "scheduled_at": scheduled_at},
                                      name="amap-tasks", daemon=True)
            self._worker = worker
            worker.start()
            handed_off = True
            return self._view(state)
        finally:
            if not handed_off:
                with self._guard:
                    self._running = False
                self.lock.release()

    def _execute_locked(self, state, *, schedule_attempt=None, scheduled_at=None):
        result = {"title": "领取当前活动已达标奖励", "status": "已跳过", "message": "当前没有可执行的奖励。"}
        retryable, write_attempted = False, False
        try:
            scheduled_date = state["automation"]["last_schedule_date"]
            try:
                identity = self._identity(state)
            except Exception:
                retryable = True
                with self._guard:
                    self._connection = {"is_login": False, "profile": {}}
                if state.get("activity"):
                    state["activity"].update(stale=True, error="账号校验失败，当前个人进度未核验。")
                raise
            state["automation"]["last_schedule_date"] = scheduled_date
            self._save(state)
            if not identity:
                result["message"] = "登录已失效，请重新扫码；未发送领奖请求。"
                return
            self._log(state, "高德网页账号已校验，正在读取官方个人活动状态。")
            try:
                activity = self._read(state, identity)
            except AmapError:
                retryable = True
                raise
            execution = activity.get("_execution") or {}
            if not execution.get("can_claim_parent"):
                result["message"] = ("当前活动尚未认可个人任务身份；未发送领奖请求。"
                                     if activity.get("is_login") is not True
                                     else "官方当前未返回满足领取条件的奖励；未发送领奖请求。")
                return
            try:
                before = self.client.bonus_records(builtin_context(), identity)
            except AmapError:
                retryable = True
                result["status"] = "执行未完成"
                result["message"] = "领奖记录读取失败，无法核对到账，本轮未发送领奖请求。"
                return
            self._log(state, "官方显示奖励可领取，正在提交当前活动领奖请求。")
            pending_retry = state["automation"]["schedule_retry"]
            if pending_retry["not_before"]:
                # A manual run may overtake a queued read retry. Persist its
                # cancellation before a possible claim, including timeouts.
                state["automation"]["last_schedule_date"] = pending_retry["date"]
                pending_retry["not_before"] = ""
                self._save(state)
            accepted = None
            claim_failed = False
            try:
                write_attempted = True
                accepted = self.client.claim_parent(builtin_context(), identity, execution["parent_task_id"])
            except Exception:
                claim_failed = True
            # A possible write is always followed by a fresh official query.
            try:
                self._read(state, identity)
            except AmapError:
                if state.get("activity"):
                    state["activity"].update(stale=True, error="领奖后状态回读失败，结果待核验。")
            try:
                after = self.client.bonus_records(builtin_context(), identity)
            except AmapError:
                after = None
            fresh = state.get("activity", {})
            after_execution = fresh.get("_execution") or {}
            same_target = all(after_execution.get(key) == execution.get(key)
                              and execution.get(key) for key in ("activity_id", "parent_task_id", "round_id"))
            verified = (after is not None and bool(after["record_ids"] - before["record_ids"])
                        and fresh.get("is_login") is True and not fresh.get("stale")
                        and not fresh.get("error") and same_target
                        and after_execution.get("authenticated") is True
                        and after_execution.get("can_claim_parent") is False
                        and after_execution.get("user_act_status") == 4)
            if accepted and accepted.get("accepted") is True and verified:
                result.update(status="已核验领取", message="官方新增领奖记录，且个人活动状态已重新读取。")
            elif claim_failed or (accepted and accepted.get("accepted") is True):
                result.update(status="待核验", message="领奖请求结果尚未充分核验，请刷新任务；不会标记为已领取。")
            else:
                reasons = {"already_claimed": "官方提示奖励已领取，本轮未新增确认记录。",
                           "incomplete": "官方提示任务尚未完成。",
                           "task_missing": "官方提示任务不存在。",
                           "activity_ended": "官方提示活动已经结束。",
                           "activity_expired": "官方提示奖励已过期。"}
                result.update(status="未领取", message=reasons.get((accepted or {}).get("reason"),
                                                           "官方未受理领奖请求，未标记完成。"))
        except Exception:
            result.update(status="执行未完成", message="执行或官方核验失败，请刷新任务后查看；未确认奖励到账。")
        finally:
            if schedule_attempt:
                # Only retry read failures before any possible write. Once a
                # claim may have been sent, retain today's consumed quota.
                state["automation"]["last_schedule_date"] = schedule_attempt["date"]
                state["automation"]["schedule_retry"] = dict(schedule_attempt)
                retry_at = _local_time(scheduled_at) + SCHEDULE_RETRY_DELAY
                if (retryable and not write_attempted
                        and schedule_attempt["attempts"] < MAX_SCHEDULE_ATTEMPTS
                        and retry_at.date().isoformat() == schedule_attempt["date"]):
                    state["automation"]["last_schedule_date"] = ""
                    state["automation"]["schedule_retry"]["not_before"] = retry_at.isoformat(timespec="seconds")
                    result["message"] += (" 未发送领奖请求，将于北京时间 " + retry_at.strftime("%H:%M")
                                          + " 再次检查（每日最多 3 次）。")
                elif retryable and not write_attempted:
                    result["message"] += " 今日自动检查不再重试；可手动检查或等待下一日。"
            state["automation"]["results"] = [result]
            state["automation"]["message"] = result["message"]
            try:
                self._log(state, result["message"])
            except AmapError:
                pass
            with self._guard:
                self._running = False
            self.lock.release()

    def trigger_due(self, current=None):
        """Check daily, with bounded delayed retries only before a claim write."""
        current = _local_time(current)
        state = self._load()
        config = state["automation"]["settings"]
        date = current.date().isoformat()
        if (not config["enabled"] or current.strftime("%H:%M") < config["time"]
                or state["automation"]["last_schedule_date"] == date or not self.login.has_session()):
            return False
        retry = state["automation"]["schedule_retry"]
        if retry["date"] == date and (retry["attempts"] >= MAX_SCHEDULE_ATTEMPTS
                or (retry["not_before"] and current < datetime.fromisoformat(retry["not_before"]))):
            return False
        try:
            self.run(scheduled_date=date, scheduled_at=current)
            return True
        except BusyError:
            return False


SERVICE = AmapService()
