"""Local Amap state and verified, anonymous activity reads."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading

from app.paths import DATA_ROOT
from .activity import ActivityClient, AmapError, BUILTIN_ACTIVITY_ID, BUILTIN_ACTIVITY_NAME, builtin_context

HOME = DATA_ROOT / "amap"
MAX_STATE_BYTES = 2 * 1024 * 1024
REFERENCE_TASKS = (
    ("review_coupon", "写真实评价 领10元打车券"),
    ("follow_creator", "关注探店达人 种草好去处"),
    ("place_checkin", "完成新地点打卡"),
    ("bind_plate", "绑定车牌 规避限行违章"),
    ("answer_question", "参加互助问答"),
    ("place_review", "完成地点评论并过审"),
    ("place_photo", "地点图片上传"),
)


class BusyError(AmapError):
    pass


class ActivityReadError(AmapError):
    pass


class AmapService:
    def __init__(self, home=None, *, client=None):
        self.path = Path(home if home is not None else HOME) / "state.json"
        self.client = client if client is not None else ActivityClient()
        self.lock = threading.Lock()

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
            with self.path.open("rb") as source:
                raw = source.read(MAX_STATE_BYTES + 1)
            if len(raw) > MAX_STATE_BYTES:
                raise ValueError
            state = json.loads(raw)
            if (not isinstance(state, dict) or type(state.get("version")) is not int
                    or state["version"] not in (1, 2) or not isinstance(state.get("activity", {}), dict)):
                raise ValueError
            if state["version"] == 1:
                old_context = state.get("context")
                same_activity = isinstance(old_context, dict) and old_context.get("act_id") == BUILTIN_ACTIVITY_ID
            else:
                same_activity = state.get("activity_id") == BUILTIN_ACTIVITY_ID
            # Migrate only matching snapshots; never reuse a captured target or identity.
            return {"version": 2, "activity_id": BUILTIN_ACTIVITY_ID,
                    "activity": state.get("activity", {}) if same_activity else {}}
        except FileNotFoundError:
            return {"version": 2, "activity_id": BUILTIN_ACTIVITY_ID, "activity": {}}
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
            os.replace(temp_path, self.path)
        except (OSError, ValueError):
            raise AmapError("无法保存高德本地记录，请检查数据目录。") from None
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _view(state):
        return {
            "ok": True,
            "connection": {
                "label": "达人账号尚未连接", "is_login": False,
                "message": "已内置官方活动查询，无需导入文件。达人账号登录与个人任务执行仍待接入。",
            },
            "tasks": [{"id": key, "title": title, "progress": None,
                       "status": "未同步", "source": "screenshot_reference",
                       "reason": "截图参考，尚未取得该任务的官方个人进度与执行方式。",
                       "can_execute": False} for key, title in REFERENCE_TASKS],
            "activity": state.get("activity", {}),
            "integration": {"mode": "builtin", "capture_required": False,
                            "activity_name": BUILTIN_ACTIVITY_NAME, "account_login_available": False},
            "capabilities": {"activity_read": True,
                             "automatic_task_execution": False, "account_login": False},
        }

    def state(self):
        """Local only: reading the page never sends an external request."""
        return self._view(self._load())

    def refresh(self):
        with self._operation():
            state = self._load()
            try:
                activity = self.client.read(builtin_context())
            except AmapError:
                # Preserve the last successful observation and its original time.
                if state.get("activity"):
                    state["activity"].update(stale=True, error="本次刷新失败，保留上次读取记录。")
                    self._save(state)
                raise ActivityReadError("官方活动资料刷新失败，未更新个人任务进度。") from None
            state["activity"] = activity
            self._save(state)
            return self.state()


SERVICE = AmapService()
