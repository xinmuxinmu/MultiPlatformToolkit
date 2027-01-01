#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QQ 音乐每日签到 + 乐迷勋章每日签到。

- 日常签到：登录 y.qq.com 后拿 uin / qqmusic_key，请求
  u6.y.qq.com/cgi-bin/musics.fcg 的 ActCenterSignNewSvr.SignIn。
  当前活动 ID 是 Z25hHGi（积分中心页实际调用，ScenesID=2）。
- 乐迷勋章：musicu.fcg 的 medalHall 系列接口。
  GetUserAllMedalByModuleID 拿账号全部勋章，SignIn 逐枚签到。
  MedalID 必须传字符串，传数字会返回 10006。

签到接口只提交一次，不重试轰炸；重复签到按成功处理。

（QQ 日签卡 / 晚安卡已移除：ti.qq.com 那套登录页是手机体验推广页，
桌面扫码授权拿不到 p_skey，点「完成登录」也不会回填，留着只会误导。）
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import gzip
import hashlib
import json
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from app.file_io import replace_file
from app.paths import DATA_ROOT

VERSION = "1.6.0"
APP_ID = "qq-tasks"

HOME = DATA_ROOT / "qq_tasks"
HOME.mkdir(parents=True, exist_ok=True)
MUSIC_CONFIG = HOME / "music.json"
STATE_PATH = HOME / "state.json"

MUSIC_ACT_ID = "Z25hHGi"
MUSIC_SCENES_ID = "2"
MUSIC_URL = "https://u6.y.qq.com/cgi-bin/musics.fcg"
MEDAL_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
MEDAL_MODULE_ID = 2   # 乐迷勋章所在的勋章模块

QQ_UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36 "
         "QQJSSDK/1.3 /ANDROIDQQMUSIC/11050108 QQMusic/11.5.1.8 H5/1")

DEFAULT_MUSIC = {"cookie": "", "sign_enable": True, "medal_enable": True,
                 "medal_tasks_enable": True, "medal_task_types": None,
                 "medal_selected_ids": None, "card_pool_enable": True,
                 "moneytree_enable": True,
                 "farm_rewards_enable": True, "farm_harvest_enable": False,
                 "http_only": True,
                 "miner_browser_enable": False,
                 "auto_all_free": True, "card_draw_enable": False,
                 "lottery_enable": True, "family_enable": True, "family_id": "",
                 "redpack_enable": True,
                 "schedule_enabled": False, "schedule_time": "09:30",
                 "schedule_followup": True}

# 浏览任务先实际访问。需要客户端完成或核实资格的任务只回读进度。
REPORT_TASK_TYPES = ("page_browsed", "homepage_browsed", "comm_jump",
                     "jump_external_app_singer")
SHARE_TASK_TYPES = ("share_song", "share_medal")
REPORT_ONLY_TASK_TYPES = (
    "watch_ads_new", "watch_ads", "watch_ads_blind_box_singer",
    "watch_ads_lottery", "second_click_ads_singer",
    "npickone_task_extra_watch_ad", "blind_task_extra_watch_ad",
    "watch_ad_pick_one_reward",
    "extra_download_watch_ads", "extra_download_active_user",
    "extra_download_new_user",
    "listen_song", "share_song", "share_medal",
    "mp_reward_light", "ai_sing_singer", "calendar_reminder",
)
# 勋章详情页其余入口的单条任务：GetTaskInfo 用 From 区分入口。
# From=12 是“好礼n选1-二次激励”，此前漏接。
EXTRA_TASK_FROMS = (1, 2, 3, 5, 6, 7, 12)
# 独立任务入口还需要实际下载、资格或视频完成回调。
EXTRA_API_TASK_TYPES = (
    "watch_ad_pick_one_reward",
    "extra_download_watch_ads", "extra_download_active_user",
    "extra_download_new_user",
)
CLIENT_VIDEO_TYPES = frozenset({"watch_ads_new", "watch_ads_blind_box_singer",
                                "watch_ads_spbox_singer",
                                "second_click_ads_singer", "npickone_task_extra_watch_ad",
                                "blind_task_extra_watch_ad", "extra_download_watch_ads",
                                "watch_ad_pick_one_reward"})
# 单次执行里每个「直接上报」类任务最多上报几次，以及两次上报之间的间隔。
REPORT_MAX_ROUNDS = 20
SHARE_REPORT_INTERVAL = 1.6

PAID_TYPE_RE = re.compile(
    r"(?:^buy_|^open_.*vip|supvip|supersubscr|super_subscr|paid|payment|"
    r"^mp_light_activity$|_light_activity_|^song_reward$|^gather_stars_|"
    r"^fan_club_open_|^ai_dou_tao_consumption|^open_.*lightsign)", re.I)
PAID_TITLE_RE = re.compile(r"购买|付费|付邮|充值|开通|续费|金币兑换|消耗金币|超级会员|开超会")

_cfg_lock = threading.Lock()
# 刷新与执行共享同一把锁，防止较早请求的旧进度晚返回后覆盖执行结果。
OPERATION_LOCK = threading.Lock()


class QQError(Exception):
    pass

# ---------------------------------------------------------------- 配置

def _load(path: Path, default: dict) -> dict:
    cfg = json.loads(json.dumps(default))
    try:
        if path.exists():
            saved = json.loads(path.read_text("utf-8"))
            if isinstance(saved, dict):
                cfg.update({k: v for k, v in saved.items() if k in cfg})
    except Exception:
        pass
    return cfg

def _save(path: Path, cfg: dict):
    with _cfg_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
        replace_file(tmp, path)

def load_music() -> dict:
    data = _load(MUSIC_CONFIG, DEFAULT_MUSIC)
    from modules.account_center import cookies as cookie_accounts
    cookie_accounts.migrate_legacy("qq_music", {"cookie": data.get("cookie", "")})
    account_id = cookie_accounts.active_account_id("qq_music")
    if account_id or cookie_accounts.was_managed("qq_music"):
        data["cookie"] = cookie_accounts.get_credentials("qq_music", account_id).get("cookie", "")
    return data

def save_music(cfg: dict, *, update_credentials: bool = True):
    data = {k: cfg.get(k, v) for k, v in DEFAULT_MUSIC.items()}
    if not isinstance(data["cookie"], str):
        raise ValueError("Cookie 必须是文本")
    data["cookie"] = norm_cookie(data["cookie"])
    for key in ("sign_enable", "medal_enable", "medal_tasks_enable", "card_pool_enable",
                "moneytree_enable", "farm_rewards_enable", "farm_harvest_enable",
                "http_only", "miner_browser_enable",
                "auto_all_free", "card_draw_enable", "lottery_enable", "family_enable",
                "redpack_enable", "schedule_enabled", "schedule_followup"):
        if not isinstance(data[key], bool):
            raise ValueError(f"{key} 必须是布尔值")
    if not isinstance(data["family_id"], str):
        raise ValueError("family_id 必须是文本")
    data["family_id"] = data["family_id"].strip()
    for key in ("medal_task_types", "medal_selected_ids"):
        if data[key] is not None:
            if not isinstance(data[key], list) or any(not isinstance(x, (str, int))
                                                     for x in data[key]):
                raise ValueError(f"{key} 必须是列表或 null")
            data[key] = list(dict.fromkeys(str(x).strip() for x in data[key] if str(x).strip()))
    from modules.qq_tasks import scheduler
    scheduler.validate_config(data)
    if not update_credentials:
        # 只改定时时保留原配置中的旧值，不把账号中心的当前登录态写回此文件。
        data["cookie"] = _load(MUSIC_CONFIG, DEFAULT_MUSIC)["cookie"]
        _save(MUSIC_CONFIG, data)
        return
    _save(MUSIC_CONFIG, data)
    from modules.account_center import cookies as cookie_accounts
    if data["cookie"] or cookie_accounts.active_account_id("qq_music"):
        cookie_accounts.set_credentials("qq_music", {"cookie": data["cookie"]}, source="settings")

def load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def save_state(data: dict):
    try:
        _save(STATE_PATH, data)
    except OSError:
        pass

# ---------------------------------------------------------------- Cookie

def parse_cookie(text: str) -> dict:
    out = {}
    for part in (text or "").replace("\r", ";").replace("\n", ";").split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out

def norm_cookie(text: str) -> str:
    text = (text or "").strip()
    if text.lower().startswith("cookie:"):
        text = text[7:]
    return "; ".join(f"{k}={v}" for k, v in parse_cookie(text).items())

def _uin_of(ck: dict) -> str:
    return str(ck.get("uin") or ck.get("wxuin") or "").strip().lstrip("o")

def music_ready(cookie: str) -> bool:
    ck = parse_cookie(cookie)
    return bool((ck.get("qqmusic_key") or ck.get("qm_keyst")) and _uin_of(ck))

def _g_tk(cookie: str) -> int:
    ck = parse_cookie(cookie)
    key = ck.get("qqmusic_key") or ck.get("qm_keyst") or ck.get("p_skey") or ck.get("skey") or ""
    h = 5381
    for ch in key:
        h = ((h << 5) + h + ord(ch)) & 0x7FFFFFFF
    return h

# ---------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # RPC endpoints are fixed. Never forward account headers to a redirect.
        return None


def _post_json(url: str, body: str, headers: dict, timeout=20) -> dict:
    req = urllib.request.Request(url, data=body.encode("utf-8"), method="POST",
                                 headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            raw = resp.read()
            if "gzip" in (resp.headers.get("Content-Encoding") or "").lower():
                raw = gzip.decompress(raw)
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            raise QQError(f"接口返回 HTTP {exc.code}，已阻止认证请求跳转") from None
        raw = exc.read()
        if not raw:
            raise QQError(f"接口返回 HTTP {exc.code}")
    except Exception:  # noqa: BLE001
        raise QQError("接口请求失败，未重试") from None
    text = raw.decode("utf-8", "ignore")
    try:
        payload = json.loads(text)
    except Exception:
        raise QQError("接口返回的不是 JSON") from None
    if not isinstance(payload, dict):
        raise QQError("接口返回结构异常")
    return payload

# ---------------------------------------------------------------- QQ 音乐

def _number(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default

def _enabled(value) -> bool:
    return value is True or str(value).lower() in ("1", "true", "yes")

def _service_result(payload: dict) -> tuple[int, object]:
    """缺 req/code 不能按成功处理，否则限流/登录页会变成假完成。"""
    if "code" not in payload or _number(payload["code"], -1) != 0:
        raise QQError(f"QQ 音乐返回错误：{payload.get('code', '缺少状态码')}")
    req = payload.get("req_0")
    if not isinstance(req, dict) or "code" not in req:
        raise QQError("QQ 音乐接口返回结构异常（缺少任务响应）")
    code = _number(req["code"], -1)
    if code in (1000, 500003):
        raise QQError("QQ 音乐 Cookie 已失效，请重新快捷登录")
    return code, req.get("data")

def _task_identity(task: dict) -> str:
    return str(task.get("TaskID") or hashlib.sha256(
        json.dumps([task.get("TaskType"), task.get("Title"), task.get("ExtInfoStr"),
                    task.get("BtnJumpURL")], ensure_ascii=False).encode()).hexdigest()[:20])

def _flatten_tasks(data: dict) -> list[dict]:
    """兼容旧 Detail[]、当前 Detail.TaskList 和顶层 TaskList。"""
    tasks = []
    seen = set()

    def collect(node):
        if isinstance(node, list):
            for item in node:
                collect(item)
        elif isinstance(node, dict):
            if "TaskType" in node or "TaskID" in node:
                key = _task_identity(node)
                if key not in seen:
                    tasks.append(node)
                    seen.add(key)
                return
            for key in ("Detail", "TaskList"):
                collect(node.get(key))

    collect(data)
    return tasks

class MusicClient:
    def __init__(self, cookie: str):
        self.allow_farm_harvest = False
        self.cookie = norm_cookie(cookie)
        ck = parse_cookie(self.cookie)
        self.uin = _uin_of(ck)
        if not music_ready(self.cookie):
            raise QQError("QQ 音乐 Cookie 里缺少 uin 或 qqmusic_key，请重新登录")

    def _comm(self) -> dict:
        return {
            "g_tk": _g_tk(self.cookie), "uin": self.uin, "format": "json",
            "inCharset": "utf-8", "outCharset": "utf-8", "notice": 0,
            "platform": "h5", "needNewCode": 1,
        }

    def _medal_call(self, module: str, method: str, param: dict):
        """勋章接口统一走 musicu.fcg，req_0 单个模块。"""
        payload = {
            "comm": self._comm(),
            "req_0": {"module": module, "method": method, "param": param},
        }
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        sign = ("zza" + "".join(random.choice("0123456789abcdef") for _ in range(10))
                + hashlib.md5(("CJBPACrRuNy7" + body).encode()).hexdigest())
        data = _post_json(f"{MEDAL_URL}?sign={sign}", body, {
            "User-Agent": QQ_UA, "Content-Type": "application/json",
            "Origin": "https://i.y.qq.com", "Referer": "https://y.qq.com/",
            "Cookie": self.cookie,
        })
        return _service_result(data)

    def medals(self) -> list[dict]:
        code, data = self._medal_call(
            "music.medalHall.MedalHallBaseDataSrv", "GetUserAllMedalByModuleID",
            {"ModuleID": MEDAL_MODULE_ID, "SortType": 2,
             "FirstDisplayPageSize": 20, "Limit": 0})
        if code != 0 or not isinstance(data, dict):
            raise QQError(f"拉取勋章列表失败（code={code}）")
        shown = {str(x.get("MedalID")): x for x in (data.get("DisplayList") or [])}
        out = []
        for item in (data.get("InfoList") or []):
            mid = str(item.get("MedalID") or "").strip()
            if not mid:
                continue
            info = shown.get(mid) or {}
            out.append({
                "id": mid,
                "name": str(info.get("Name") or ""),
                "level": int(item.get("Level") or 0),
                "pic": str(info.get("PicURL") or ""),
            })
        return out

    def medal_status(self, medal_id: str) -> dict:
        code, data = self._medal_call(
            "music.medalHall.MedalSignInSrv", "GetSignInDetailPage",
            {"MedalID": str(medal_id)})
        if code != 0 or not isinstance(data, dict):
            raise QQError(f"查询勋章状态失败（code={code}）")
        return {
            "signed": int(data.get("HasSignIn") or 0) == 1,
            "continue_days": int(data.get("ContinueDays") or 0),
            "sign_number": int(data.get("SignInNumber") or 0),
        }

    def medal_sign(self, medal_id: str) -> dict:
        """单枚勋章签到；返回签到后的状态，失败抛 QQError。

        SignInMode=1 / NeedMedalFanValue=1 是勋章详情页实际发的参数，
        少了这两个会返回 10000。
        """
        code, _ = self._medal_call(
            "music.medalHall.MedalSignInSrv", "SignIn",
            {"MedalID": str(medal_id), "NeedMedalFanValue": 1, "SignInMode": 1})
        if code in (30001, 40001):
            return {"already": True, "signed": True,
                    "continue_days": 0, "sign_number": 0,
                    "msg": "今天已经签到过了"}
        if code != 0:
            raise QQError(f"签到失败（code={code}）")
        try:
            st = self.medal_status(medal_id)
        except QQError as exc:
            return {"signed": None, "already": False, "verified": False,
                    "msg": "签到已提交，状态待核对", "verify_error": str(exc)}
        if not st["signed"]:
            return {**st, "already": False, "verified": True,
                    "msg": "签到已提交，服务端尚未确认完成"}
        st["already"] = False
        extra = []
        if st.get("continue_days"):
            extra.append(f"连续 {st['continue_days']} 天")
        if st.get("sign_number"):
            extra.append(f"累计 {st['sign_number']} 次")
        st["msg"] = "签到成功" + (f"（{'，'.join(extra)}）" if extra else "")
        return st

    def task_list(self, medal_id: str) -> list[dict]:
        code, data = self._medal_call(
            "music.medalHall.MedalTaskSrv", "GetTaskList",
            {"From": 1, "MedalID": str(medal_id)})
        if code != 0 or not isinstance(data, dict):
            raise QQError(f"拉取勋章任务失败（code={code}）")
        # The production page uses this response-level flag for the current
        # medal's deluxe-box entitlement. It is separate from Super VIP.
        enabled = data.get("SuperBoxEnabled")
        tasks = []
        for row in _flatten_tasks(data):
            task = dict(row)
            task.pop("_SuperBoxEnabled", None)
            if _enabled(task.get("SuperBoxOnly")) and type(enabled) is bool:
                task["_SuperBoxEnabled"] = enabled
            tasks.append(task)
        return tasks

    def report_task(self, medal_id: str, task: dict) -> tuple[bool, int]:
        code, _ = self._medal_call(
            "music.medalHall.MedalTaskSrv", "CgiReportCondition",
            {"TaskType": str(task.get("TaskType") or ""),
             "MedalID": str(medal_id),
             "ExtInfoStr": str(task.get("ExtInfoStr") or "")})
        return code == 0, code

    def report_share(self, medal_id: str, task: dict) -> tuple[bool, int]:
        """上报一次分享完成。

        分享类任务（share_song / share_medal）没有网页入口，官方客户端的
        分享面板点完就是发一次 CgiReportCondition；服务端不校验分享渠道，
        只按次累加，所以每次都单独上报并由调用方回读进度确认，不批量盲报。
        """
        return self.report_task(medal_id, task)

    def extra_tasks(self, medal_id: str) -> list[dict]:
        """勋章详情页其它入口的单条任务（抽奖球、二次激励、盲盒、N选1 等）。

        GetTaskList 只给主任务列表；这些入口的任务靠 GetTaskInfo 按 From
        读取，另有“限时惊喜任务”和“免费领礼物”走 MedalExtraTaskSrv。
        单个入口失败不影响其它入口。
        """
        out = []
        seen = set()

        def add(task):
            if not isinstance(task, dict):
                return
            if not str(task.get("TaskType") or "").strip():
                return
            key = _task_identity(task)
            if key in seen:
                return
            seen.add(key)
            out.append(task)

        for frm in EXTRA_TASK_FROMS:
            try:
                code, data = self._medal_call(
                    "music.medalHall.MedalTaskSrv", "GetTaskInfo",
                    {"From": frm, "GroupKeyType": 1, "GroupKey": str(medal_id)})
            except QQError:
                continue
            if code != 0 or not isinstance(data, dict):
                continue
            add(data.get("Info"))
        try:
            code, data = self._medal_call(
                "music.medalHall.MedalExtraTaskSrv", "GetExtraTaskInfo",
                {"MedalID": str(medal_id), "ModuleIDs": [1]})
        except QQError:
            pass
        else:
            if code == 0 and isinstance(data, dict):
                for task in _flatten_tasks(data):
                    add(task)
        try:
            code, data = self._medal_call(
                "music.medalHall.MedalExtraTaskSrv", "GetWatchAdPickOneModule",
                {"MedalID": str(medal_id)})
        except QQError:
            pass
        else:
            if code == 0 and isinstance(data, dict):
                add(data.get("WatchAdTask"))
        return out

    def visit_task(self, task: dict) -> None:
        """仅通过 HTTP 请求真实任务入口，不启动浏览器或本机客户端。"""
        from modules.qq_tasks.http_tasks import TaskHTTPError, visit_task_url
        try:
            visit_task_url(_task_url(task), parse_cookie(self.cookie), QQ_UA)
        except TaskHTTPError as exc:
            raise QQError(str(exc)) from None

    def play_http_game(self, task: dict) -> dict:
        """只调已接入的 HTTP 游戏协议，完成情况由服务端回读确认。"""
        from modules.qq_tasks.flip_games import FlipGameError, parse_flip_target
        from modules.qq_tasks.merge_game import (MergeGameError, parse_merge_target,
                                                  play_free_merge_game)
        from modules.qq_tasks.tower_game import (TowerGameError, parse_tower_target,
                                                 play_free_tower_game)
        try:
            issue, biz = parse_flip_target(_task_url(task))
        except FlipGameError:
            for parser, play, error in (
                    (parse_merge_target, play_free_merge_game, MergeGameError),
                    (parse_tower_target, play_free_tower_game, TowerGameError)):
                try:
                    target = parser(_task_url(task))
                except error:
                    continue
                try:
                    return play(self, target)
                except error as exc:
                    raise QQError(str(exc)) from None
            raise QQError("此游戏尚未验证纯 HTTP 流程")
        return self.flip_card_challenge(issue, biz)

    def set_free_companion(self, task: dict) -> dict:
        from modules.qq_tasks.free_actions import ActionError, select_free_companion
        try:
            return select_free_companion(self, task)
        except ActionError as exc:
            raise QQError(str(exc)) from exc

    def grow_free_fan_flowers(self, task: dict) -> dict:
        from modules.qq_tasks.farm_actions import FarmError, perform_free_farm
        try:
            result = perform_free_farm(self, task, allow_harvest=self.allow_farm_harvest)
            if result.get("cleared"):
                self.allow_farm_harvest = False
            return result
        except FarmError as exc:
            if exc.changed:
                self.allow_farm_harvest = False
            raise QQError(str(exc)) from None

    def praise_rank(self, medal_id: str, need: int) -> tuple[int, int]:
        """给排行榜上未点赞的乐迷点赞，返回 (成功数, 失败数)。"""
        code, data = self._medal_call(
            "music.medalHall.MedalRankListSrv", "GetRankModule",
            {"MedalID": str(medal_id), "FirstPageSize": 20,
             "From": 1, "Target": ""})
        if code != 0 or not isinstance(data, dict):
            raise QQError(f"拉取勋章排行失败（code={code}）")
        items = ((data.get("FirstTabDetail") or {}).get("ItemList")) or []
        got = bad = 0
        for item in items:
            if got >= need:
                break
            if _enabled(item.get("IsPraised")):
                continue
            enc = str(item.get("ItemID") or "").strip()
            if not enc:
                continue
            code, _ = self._medal_call(
                "music.medalHall.MedalAppreciationSrv", "PraiseMedal",
                {"From": 1, "Oper": 1, "MedalID": str(medal_id), "EncUin": enc})
            if code == 0:
                got += 1
                time.sleep(random.uniform(0.6, 1.1))
            else:
                bad += 1
        return got, bad

    # ---------------------------------------------------------------- 歌词卡/抽卡页

    def draw_card(self, pool_id: str, *, allow_existing_chances: bool = False) -> dict:
        """显式启用后，普通卡池只使用一张已有抽卡次数，不购买或兑换。"""
        if allow_existing_chances is not True:
            raise QQError("使用已有抽卡次数的开关未开启")
        pool = str(pool_id)
        if not re.fullmatch(r"[0-9A-Za-z-]+", pool):
            raise QQError("抽卡任务缺少有效卡池")
        module = "music.medalCard.MedalCardSrv"
        code, home = self._medal_call(module, "GetCardHomepage", {"PoolID": pool})
        if code != 0 or not isinstance(home, dict):
            raise QQError("无法确认普通卡池状态，未抽卡")
        vip = home.get("SVipPoolInfo")
        status = home.get("StatusInfo")
        if (not isinstance(vip, dict) or vip.get("SVipPool") is not False
                or not isinstance(status, dict) or _number(status.get("Status"), -1) != 0):
            raise QQError("卡池付费属性或开放状态不明确，未抽卡")
        if _number(vip.get("SinglePrice"), -1) != 0 or _number(vip.get("TenPrice"), -1) != 0:
            raise QQError("卡池含付费抽取配置，未抽卡")
        balance = _number(home.get("RemainDraws"))
        if balance < 1:
            raise QQError("没有可用的普通抽卡次数，不自动购买")
        code, order = self._medal_call(module, "GenerateOrderID", {"PoolID": pool})
        order_id = (order or {}).get("OrderID") if isinstance(order, dict) else None
        if code != 0 or not isinstance(order_id, str) or not order_id or len(order_id) > 256:
            raise QQError("无法生成单次抽卡流水，未抽卡")
        code, data = self._medal_call(module, "DrawCard", {
            "PoolID": pool, "Num": 1, "OrderID": order_id, "InviterEncUin": ""})
        if code != 0:
            raise QQError(f"单次抽卡未成功（code={code}），不重试或购买")
        if not isinstance(data, dict) or not isinstance(data.get("Cards"), list) or not data["Cards"]:
            raise QQError("抽卡已提交但响应缺少卡片，需刷新确认，不重复抽取")
        remaining = _number(data.get("RemainDraws"), -1)
        if remaining != balance - 1:
            raise QQError("抽卡已提交但次数变化待核对，不重复抽取")
        return {"ok": True, "drawn": 1, "remaining": remaining,
                "msg": "已使用1次普通抽卡次数，等待勋章任务核对"}

    def card_pool_signin(self, pool_id: str) -> dict:
        """抽卡页每日签到。

        GetDailySignInTask 只是读取阶梯；真正签到要按当前阶梯的
        ExtInfoStr 调 MedalCardTaskSrv.CgiTaskReport（网页端同款）。
        """
        code, d = self._medal_call("music.medalCard.MedalCardTaskSrv",
                                   "GetDailySignInTask", {"PoolID": str(pool_id)})
        if code != 0:
            raise QQError(f"抽卡页签到状态拉取失败（code={code}）")
        if not isinstance(d, dict):
            raise QQError("抽卡页签到状态结构异常")
        data = d
        if int(data.get("HasSignIn") or 0) == 1:
            return {"ok": True, "signed": True, "already": True, "msg": "今天已经签到过了"}
        tasks = data.get("SignInTask") or []
        if not tasks:
            raise QQError("抽卡页没有可签到的阶梯任务")
        try:
            idx = int(data.get("CurrLadderIndex") or 0)
        except (TypeError, ValueError):
            idx = 0
        if not isinstance(tasks, list) or not 0 <= idx < len(tasks):
            raise QQError("抽卡页签到阶梯已变化，请在官方页面查看")
        task = tasks[idx]
        if not isinstance(task, dict) or not task.get("ExtInfoStr"):
            raise QQError("抽卡页当前签到阶梯缺少上报凭证")
        code, _ = self._medal_call(
            "music.medalCard.MedalCardTaskSrv", "CgiTaskReport",
            {"GroupKeyType": 1, "GroupKey": str(pool_id),
             "ExtInfoStr": str(task.get("ExtInfoStr") or ""),
             "CustomExt": {}})
        if code != 0:
            raise QQError(f"抽卡页签到上报被拒绝（code={code}）")
        code, d = self._medal_call("music.medalCard.MedalCardTaskSrv",
                                   "GetDailySignInTask", {"PoolID": str(pool_id)})
        if code != 0 or int((d or {}).get("HasSignIn") or 0) != 1:
            raise QQError("抽卡页签到上报后状态仍未生效")
        return {"ok": True, "signed": True, "already": False, "msg": "签到完成"}

    def complete_card_pool_visits(self, pool_id: str) -> dict:
        """实际访问已核验的普通卡池免费页面，并尝试可推进的歌词卡任务。"""
        from modules.qq_tasks.card_tasks import (
            CardTaskError, complete_free_card_ad_reports,
            complete_free_card_visits)
        try:
            visits = complete_free_card_visits(self, pool_id)
        except CardTaskError as exc:
            raise QQError(str(exc)) from None
        try:
            reports = complete_free_card_ad_reports(self, pool_id)
        except CardTaskError as exc:
            reports = {"ok": False, "attempted": 0, "done": 0,
                       "pending": 0, "errors": [str(exc)],
                       "verified": False, "changed": False,
                       "msg": str(exc)}
        except Exception:
            raise QQError("歌词卡看视频任务状态读取失败") from None
        merged = dict(visits)
        merged["done"] = visits.get("done", 0) + reports.get("done", 0)
        merged["pending"] = visits.get("pending", 0) + reports.get("pending", 0)
        merged["attempted"] = visits.get("attempted", 0) + reports.get("attempted", 0)
        merged["verified"] = bool(visits.get("verified")) and bool(reports.get("verified"))
        merged["changed"] = bool(visits.get("changed")) or bool(reports.get("changed"))
        merged["ok"] = bool(visits.get("ok")) and bool(reports.get("ok"))
        merged["errors"] = list(visits.get("errors") or []) + list(reports.get("errors") or [])
        if reports.get("balance_after") is not None:
            merged["balance_after"] = reports.get("balance_after")
        merged["ad_reports"] = reports
        merged["msg"] = "；".join(x for x in (visits.get("msg"), reports.get("msg")) if x)
        return merged

    def match_card_challenge(self, pool_id: str) -> dict:
        """使用一局现有免费机会，按真实牌局、计时和到账回读核对。"""
        from modules.qq_tasks.match_card_game import MatchCardGameError, play_free_match_card_game
        try:
            return play_free_match_card_game(self, pool_id)
        except MatchCardGameError as exc:
            error = QQError(str(exc))
            error.changed, error.readback = exc.changed, exc.readback
            raise error from None

    def flip_card_challenge(self, issue: str, biz: str = "medalcard",
                            max_games: int = 3) -> dict:
        """HTTP 开局、按实际规则配对及结算；逐局核对免费次数和奖励。"""
        from modules.qq_tasks.flip_games import FlipGameError, play_free_flip_games
        try:
            return play_free_flip_games(self, issue, biz, max_games)
        except FlipGameError as exc:
            raise QQError(str(exc)) from None

    def miner_challenge(self, pool_id: str) -> dict:
        """使用 HTTP 和实时数值规则游玩，独立核对免费体力与抽卡余额。"""
        from modules.qq_tasks.miner_http import MinerGameError, play_free_miner_game
        try:
            return play_free_miner_game(self, pool_id)
        except MinerGameError as exc:
            error = QQError(str(exc))
            error.changed, error.readback = exc.changed, exc.readback
            raise error from None

    def _act_call(self, method: str, param: dict):
        payload = {
            "comm": {**self._comm(), "ct": 23, "cv": 0, "mesh_devops": "DevopsBase"},
            "req_0": {
                "module": "music.actCenter.ActCenterSignNewSvr",
                "method": method, "param": param,
            },
        }
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        sign = ("zza" + "".join(random.choice("0123456789abcdef") for _ in range(10))
                + hashlib.md5(("CJBPACrRuNy7" + body).encode()).hexdigest())
        url = (f"{MUSIC_URL}?_webcgikey={method}"
               f"&_={int(time.time() * 1000)}&sign={sign}")
        data = _post_json(url, body, {
            "User-Agent": QQ_UA, "Content-Type": "application/json",
            "Origin": "https://i.y.qq.com",
            "Referer": "https://i2.y.qq.com/n3/client/pages/points_center/index.html",
            "Cookie": self.cookie,
        })
        code, result = _service_result(data)
        if code != 0:
            raise QQError(f"QQ 音乐签到失败（code={code}）")
        if not isinstance(result, dict):
            raise QQError("QQ 音乐签到响应缺少数据")
        ret = _number(result.get("retCode"), 0)
        if ret != 0:
            raise QQError(f"QQ 音乐签到失败：{result.get('retMsg') or ret}")
        return result

    def sign_status(self) -> dict:
        result = self._act_call("GetSignInSummary", {"ActID": MUSIC_ACT_ID})
        info = result.get("Info") or {}
        return {
            "signed": int(info.get("IsSignIn") or 0) == 1,
            "continue_days": int(info.get("ContinueSignInCount") or 0),
            "total_days": int(info.get("AccSignInCount") or 0),
        }

    def sign(self) -> tuple[bool, str]:
        result = self._act_call(
            "SignIn", {"ActID": MUSIC_ACT_ID, "ScenesID": MUSIC_SCENES_ID})
        info = result.get("Info") or {}
        if int(info.get("IsSignIn") or 0) != 1:
            raise QQError("QQ 音乐签到接口没有返回已签到状态")
        days = int(info.get("ContinueSignInCount") or 0)
        total = int(info.get("AccSignInCount") or 0)
        tail = []
        if days:
            tail.append(f"连续 {days} 天")
        if total:
            tail.append(f"累计 {total} 天")
        return True, "签到成功" + (f"（{'，'.join(tail)}）" if tail else "")

# ---------------------------------------------------------------- 乐迷勋章

def selected_medal_progress(config: dict) -> dict:
    """只回读所选歌手的主清单，不改写运行记录或返回任务凭据、跳转地址。"""
    ids = config.get("medal_selected_ids")
    wanted = None if ids is None else {str(x) for x in ids} if isinstance(ids, list) else set()
    if wanted is not None and not wanted:
        raise QQError("尚未选择要核对的歌手")
    client = MusicClient(config["cookie"])
    rows = []
    for medal in client.medals():
        mid = str(medal["id"])
        if wanted is not None and mid not in wanted:
            continue
        row = {"name": medal.get("name") or "乐迷勋章"}
        try:
            views = [_task_view(t, allow_card_draw=config.get("card_draw_enable") is True)
                     for t in client.task_list(mid)]
            row.update(task_total=len(views), task_done=sum(v["done"] for v in views),
                       tasks=[{k: v[k] for k in ("name", "finish", "need", "done", "capability")}
                              for v in views])
        except QQError as exc:
            row["task_error"] = str(exc)
        rows.append(row)
    if not rows:
        raise QQError("当前账号未找到所选勋章，请核对账号和歌手选择")
    return {"ok": True, "medals": rows, "at": int(time.time())}


def refresh_medals(cookie: str) -> dict:
    """只读拉取账号全部乐迷勋章的今日签到状态。"""
    client = MusicClient(cookie)
    allow_card_draw = load_music().get("card_draw_enable", False) is True
    medals = client.medals()
    for m in medals:
        try:
            m.update(client.medal_status(m["id"]))
        except QQError as exc:
            m.update({"signed": None, "error": str(exc)})
        try:
            tasks = client.task_list(m["id"])
            views = [_task_view(t, allow_card_draw=allow_card_draw) for t in tasks]
            m["task_total"] = len(views)
            m["task_done"] = sum(1 for v in views if v["done"])
            m["tasks"] = views
        except QQError as exc:
            m["task_error"] = str(exc)
        if not m.get("name"):
            m["name"] = f"勋章 {m['id']}"
    signed = sum(1 for m in medals if m.get("signed"))
    return {"ok": True, "signed": signed, "total": len(medals),
            "medals": medals, "at": int(time.time())}

def _task_done(t: dict) -> bool:
    total = _number(t.get("TotalTimes"))
    achieved = _number(t.get("AchievedTimes"))
    return _number(t.get("Status")) == 2 or (total > 0 and achieved >= total)

def _pool_id(task: dict) -> str:
    # 先解析官方入口的嵌套网页地址；直接 unquote 整条应用链接会把
    # 内层查询参数误作外层参数，也会漏掉位于内层首项的 pool_id。
    url = _task_url(task)
    value = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("pool_id", [""])[0]
    return value if re.fullmatch(r"[0-9A-Za-z-]+", value) else ""

def _task_url(task: dict) -> str:
    """只允许官方活动网页；应用协议/本地文件交给用户手动处理。"""
    typ = str(task.get("TaskType") or "").strip()
    if typ == "jump_external_app_singer":
        ext = task.get("Ext") or {}
        if isinstance(ext, dict):
            container = str(ext.get("containerID") or "")
            if re.fullmatch(r"[A-Za-z0-9_-]+", container):
                return "https://weibo.com/p/" + container
    url = str(task.get("BtnJumpURL") or "").strip().replace("&amp;", "&")
    if typ == "mini_game_singer" and url.lower() in ("", "none"):
        try:
            ext_info = json.loads(task.get("ExtInfoStr") or "{}")
        except (TypeError, ValueError):
            ext_info = {}
        if isinstance(ext_info, dict):
            url = str(ext_info.get("BtnJumpURL") or "").strip()
    for _ in range(3):
        if any(ord(c) < 32 or ord(c) == 127 for c in url):
            return ""
        try:
            parsed = urllib.parse.urlparse(url)
            port = parsed.port
        except ValueError:
            return ""
        if parsed.scheme in ("http", "https"):
            host = (parsed.hostname or "").lower()
            if (parsed.username or parsed.password
                    or port not in (None, 443 if parsed.scheme == "https" else 80)):
                return ""
            if any(host == d or host.endswith("." + d)
                   for d in ("qq.com", "weibo.com", "weibo.cn")):
                return urllib.parse.urlunparse(parsed._replace(scheme="https"))
            return ""
        query = urllib.parse.parse_qs(parsed.query)
        nested = query.get("url") or query.get("weburl") or []
        if not nested:
            return ""
        url = nested[0]
    return ""


def _linkless_browsed(task: dict) -> bool:
    """没有网页入口，或仅提供 QQ 音乐客户端唤起链接的浏览任务。"""
    raw = str(task.get("BtnJumpURL") or "").strip().replace("&amp;", "&")
    if not raw:
        return True
    try:
        scheme = urllib.parse.urlparse(raw).scheme.lower()
    except ValueError:
        return False
    return scheme in ("qqmusic", "qqmusiclite")


def _client_requirement(typ: str) -> str:
    if typ in ("extra_download_active_user", "extra_download_new_user"):
        return "免费限时惊喜任务，需广告 SDK 核对新老用户资格及真实安装、激活或浏览结果，当前 HTTP 流程尚未接通"
    if typ in CLIENT_VIDEO_TYPES or typ.startswith("second_click_ads"):
        return "免费广告任务，当前 HTTP 执行器尚不能完成观看视频和奖励验证"
    if "listen" in typ or typ.startswith("song_listening"):
        return "免费完整收听任务，当前尚未验证 HTTP 收听计入对应歌手勋章进度的流程"
    if typ.startswith("mp_reward_light"):
        return "免费歌曲推广任务，当前 HTTP 执行器尚未接入对应广告播放和奖励验证"
    if typ == "ai_sing_singer":
        return "请在 QQ 音乐核实免费制作资格并完成演唱应援，程序不上传或发布作品"
    return ""


def _attempt_report_only(task: dict) -> bool:
    typ = str(task.get("TaskType") or "").strip()
    if _client_requirement(typ):
        return False
    return bool(
        typ in SHARE_TASK_TYPES or typ in REPORT_ONLY_TASK_TYPES
        or (typ == "page_browsed" and not _task_url(task) and _linkless_browsed(task))
        or "share" in typ or typ == "calendar_reminder")


def _report_rejection(task: dict, code) -> str:
    message = f"上报被拒绝（code={code}）"
    typ = str(task.get("TaskType") or "").strip()
    if code not in (20555, 10014) and not (code == 10000 and typ in EXTRA_API_TASK_TYPES):
        return message
    # 错误码本身不能证明具体缺少哪项条件；按任务类型提供官方处理入口，
    # 不把拒绝误报成网络故障，也不承诺重复上报可以完成任务。
    if typ in ("extra_download_active_user", "extra_download_new_user"):
        hint = "请在QQ音乐限时惊喜任务中核对新老用户资格及活动条件"
    elif "watch_ad" in typ or typ.startswith("second_click_ads"):
        hint = "请在QQ音乐官方入口完整观看对应视频并确认奖励后刷新"
    elif "listen" in typ or typ.startswith("song_listening"):
        hint = "请在QQ音乐官方客户端完成对应歌曲收听后刷新"
    elif typ.startswith("mp_reward_light"):
        hint = "请在QQ音乐官方入口完成歌曲推广并确认记录后刷新"
    elif typ == "ai_sing_singer":
        hint = "请在QQ音乐官方入口完成演唱应援并确认作品后刷新"
    else:
        hint = "请在QQ音乐官方入口核对任务前置条件后刷新"
    return f"{message}；{hint}"


def _payment_destination(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    path = urllib.parse.unquote(parsed.path).lower()
    return (host.startswith(("pay.", "payment.", "paycenter."))
            or bool(re.search(
                r"(?:^|/)(?:pay|pay_ark_popup|payment|checkout|purchase|recharge|buysong|buy)(?:/|\.|$)",
                path)))


def _task_capability(task: dict, *, allow_card_draw: bool = False) -> tuple[str, str]:
    typ = str(task.get("TaskType") or "").strip()
    title = str(task.get("Title") or task.get("TaskName") or "")
    if (PAID_TYPE_RE.search(typ) or PAID_TITLE_RE.search(title)
            or _payment_destination(_task_url(task))):
        return "paid", "付费、购买或兑换类任务不自动执行"
    if _enabled(task.get("SuperBoxOnly")):
        enabled = task.get("_SuperBoxEnabled")
        if enabled is False:
            return "paid", "当前勋章未解锁豪华宝箱权益，解锁需要付款，未执行"
        if enabled is not True:
            return "manual", "当前勋章的豪华宝箱权益状态未确认，保留待核对"
    if _number(task.get("Status")) in (3, 4):
        return "unavailable", "服务端已隐藏或结束此任务"
    if _number(task.get("BtnState")) == 1 and not _task_done(task):
        return "unavailable", "服务端暂未开放此任务，请查看官方页面的前置条件"
    if typ == "sign_in":
        return "auto", "由每日勋章签到处理"
    requirement = _client_requirement(typ)
    if requirement:
        return "manual", requirement
    if typ == "medal_praised_singer":
        return "auto", "对排行榜中尚未点赞的乐迷实际点赞"
    if typ == "medal_card_draw_card":
        if allow_card_draw and _pool_id(task):
            return "auto", "仅普通卡池使用1次已有抽卡次数；付费卡池或余额不明时跳过"
        return "manual", "需开启“允许使用已有普通抽卡次数”，每任务最多1次，不自动购买"
    if _attempt_report_only(task):
        return "auto", "尝试提交任务条件，以官方进度为准。未计入时请在 QQ 音乐完成对应操作后核对"
    if typ == "set_medal_role_ai_player_singer":
        from modules.qq_tasks.free_actions import ActionError, parse_companion_target
        try:
            parse_companion_target(task)
        except ActionError:
            return "manual", "播放器任务入口缺少有效的免费角色信息，请在官方客户端处理"
        return "auto", "仅设置免费已解锁、未绑定其他艺人的播放器，随后核对任务进度"
    if typ == "farm_game_plant_fan_flower":
        from modules.qq_tasks.farm_actions import FarmError, parse_farm_target
        try:
            parse_farm_target(task)
        except FarmError:
            return "manual", "农场入口缺少可核对的守护歌手信息"
        return "auto", "同歌手使用已有或每日免费领取的普通乐迷花种子，自然成熟并实际收获后核对进度"
    if "game" in typ or "farm" in typ or typ in ("play_bounce", "play_guess"):
        from modules.qq_tasks.flip_games import FlipGameError, parse_flip_target
        try:
            parse_flip_target(_task_url(task))
        except FlipGameError:
            from modules.qq_tasks.merge_game import MergeGameError, parse_merge_target
            try:
                parse_merge_target(_task_url(task))
            except MergeGameError:
                from modules.qq_tasks.tower_game import TowerGameError, parse_tower_target
                try:
                    parse_tower_target(_task_url(task))
                except TowerGameError:
                    return "manual", "此游戏尚未验证纯 HTTP 流程"
                return "auto", "HTTP 免费开局，按实际时间计算盖楼轨迹并结算；不支持的规则停止提交"
            return "auto", "HTTP 免费开局，运行官方合成物理规则后结算并核对任务，广告恢复体力仍待接入"
        return "auto", "HTTP 开局、按规则逐步配对及结算，核对免费次数和奖励"
    # 活动页的推广标题可能提到分享；实际勋章任务仍可只是浏览。
    # 与官方 handleCommonTask/handlePostTask 一致，仅放行服务端明确
    # 声明需要上报的浏览类型，真实访问后再由任务列表确认进度。
    declared_browse = (typ in REPORT_TASK_TYPES
                       and _enabled(task.get("NeedReportCondition"))
                       and bool(_task_url(task)))
    if "skin_blind_box" in str(task.get("BtnJumpURL") or "") and not declared_browse:
        return "manual", "盲盒页面还需实际参与活动，仅浏览不足以完成"
    if typ == "jump_external_app_singer" and _task_url(task):
        return "auto", "访问官方支持的微博网页入口后上报，再核对进度"
    if declared_browse:
        return "auto", "按服务端声明访问任务网页后上报，再核对进度"
    if typ in REPORT_TASK_TYPES:
        return "manual", "服务端未提供可上报的网页任务条件，请在官方客户端完成"
    return "manual", "此任务尚无可验证的 HTTP 自动流程"


def _task_view(task: dict, *, verified: bool = True, allow_card_draw: bool = False) -> dict:
    typ = str(task.get("TaskType") or "").strip()
    capability, reason = _task_capability(task, allow_card_draw=allow_card_draw)
    finish, need = _number(task.get("AchievedTimes")), _number(task.get("TotalTimes"))
    if typ == "mini_game_singer" and "starlight_game" in _task_url(task):
        try:
            progress = json.loads(task.get("ExtInfoStr") or "{}")
        except (TypeError, ValueError):
            progress = {}
        if isinstance(progress, dict):
            played = _number(progress.get("PlayedCount"), -1)
            total = _number(progress.get("TotalPlayCount"), -1)
            if 0 <= played <= total and total > 0:
                finish, need = played, total
    return {
        "id": _task_identity(task),
        "name": _task_title(task) or "未命名任务",
        "type": typ,
        "finish": finish,
        "need": need,
        "done": _task_done(task),
        "auto": capability == "auto",
        "capability": capability,
        "free": capability != "paid",
        "client_required": capability == "manual" and bool(_client_requirement(typ)),
        "reason": reason,
        "url": _task_url(task),
        "verified": verified,
    }

def _selected_task_types(selected) -> set[str] | None:
    if not isinstance(selected, (list, tuple, set)):
        return None  # 默认按当前服务端任务的能力动态选择，兼容新增免费浏览任务。
    return {str(x).strip() for x in selected if str(x or "").strip()}


def _free_pending_summary(main, extra, picked):
    """Keep every selected unpaid task visible, independently of executor support.

    Extra task identifiers, URLs and reporting proofs stay inside the worker.
    These safe rows describe remaining work and never imply an action occurred.
    """
    def pending(rows):
        return [{key: row[key] for key in ("name", "type", "finish", "need",
                                           "client_required", "reason", "verified")}
                for row in rows if not row["done"] and row["free"]
                and row["type"] != "sign_in"
                and (picked is None or row["type"] in picked)]

    main_rows, extra_rows = pending(main), pending(extra)
    return {"main": main_rows, "extra": extra_rows,
            "total": len(main_rows) + len(extra_rows),
            "client_required": sum(row["client_required"] for row in main_rows + extra_rows)}


def _task_title(task: dict) -> str:
    typ = str(task.get("TaskType") or "").strip()
    fallback = {"extra_download_active_user": "限时惊喜 · 活跃用户任务",
                "extra_download_new_user": "限时惊喜 · 新用户任务"}
    title = str(task.get("Title") or task.get("TaskName") or typ)
    return fallback.get(typ, typ) if title == typ else title


def _eligible_visit(task: dict) -> bool:
    """补做只限能实际访问的免费网页，不追加抽卡、游戏或仅上报的动作。"""
    return (task.get("TaskType") in REPORT_TASK_TYPES and bool(_task_url(task))
            and _enabled(task.get("NeedReportCondition"))
            and _task_capability(task)[0] == "auto")


def _run_medal_action(client, medal_id, task, need, read_tasks, *, allow_card_draw):
    typ = str(task.get("TaskType") or "").strip()
    if typ == "medal_praised_singer":
        got, _bad = client.praise_rank(medal_id, min(need, 20))
        if got < min(need, 20):
            raise QQError(f"本次点赞 {got}/{need}，可能没有可点赞对象")
        return None
    if typ == "set_medal_role_ai_player_singer":
        return client.set_free_companion(task)
    if typ == "medal_card_draw_card":
        return client.draw_card(_pool_id(task), allow_existing_chances=allow_card_draw)
    if typ == "farm_game_plant_fan_flower":
        return client.grow_free_fan_flowers(task)
    if "game" in typ or "farm" in typ or typ in ("play_bounce", "play_guess"):
        return client.play_http_game(task)

    # 每一步都使用同一任务最新的入口和参数。回读未增长时不重复提交。
    identity = _task_identity(task)
    report_only = _attempt_report_only(task)
    rounds = min(need, REPORT_MAX_ROUNDS)
    for sent in range(1, rounds + 1):
        if not report_only:
            client.visit_task(task)
        reporter = client.report_share if "share" in typ else client.report_task
        ok, code = reporter(medal_id, task)
        if not ok:
            raise QQError(_report_rejection(task, code))
        if sent == rounds:
            break
        time.sleep(1.0)
        current = read_tasks().get(identity)
        if (current is None or _task_done(current)
                or str(current.get("TaskType") or "").strip() != typ
                or _task_capability(current, allow_card_draw=allow_card_draw)[0] != "auto"
                or _attempt_report_only(current) != report_only
                or _number(current.get("AchievedTimes")) <= _number(task.get("AchievedTimes"))):
            break
        task = current
    if report_only:
        return {"msg": f"条件上报 {sent} 次"}
    return None


def complete_medal_tasks(client: MusicClient, medal_id: str, selected=None, *,
                         allow_card_draw: bool = False) -> dict:
    """执行真实动作并以服务端回读为准；写请求不盲目重试。"""
    try:
        tasks = client.task_list(medal_id)
    except QQError:
        time.sleep(1.0)
        tasks = client.task_list(medal_id)
    initial = {_task_identity(t): t for t in tasks}
    latest = initial
    seen = set(initial)
    paused_farms = {}
    picked = _selected_task_types(selected)
    failures, extra_failures, actions = {}, {}, {}
    manual, paid, unavailable = [], [], []
    attempted = {}
    extra_messages = []
    card_pools = {_pool_id(t) for t in tasks if _pool_id(t)}

    def read_tasks():
        nonlocal latest
        latest = {_task_identity(t): t for t in client.task_list(medal_id)}
        seen.update(latest)
        return latest

    def verify_tasks():
        try:
            read_tasks()
        except QQError:
            time.sleep(1.0)
            try:
                read_tasks()
            except QQError as exc:
                return str(exc)  # 保留上一次已确认进度，不补造完成状态。
        return ""

    def run_main(rows, *, followup=False):
        for identity, original in rows.items():
            # 此前的阶梯回读可能已完成、撤下或改变了后续任务。
            task = latest.get(identity)
            if (task is None or identity in attempted or _task_done(original) or _task_done(task)
                    or original.get("TaskType") != task.get("TaskType")):
                continue
            typ = str(task.get("TaskType") or "").strip()
            if typ == "sign_in" or (picked is not None and typ not in picked):
                continue
            if task is not original and _task_capability(original, allow_card_draw=allow_card_draw)[0] != "auto":
                continue
            if followup and not _eligible_visit(task):
                continue
            if _task_capability(task, allow_card_draw=allow_card_draw)[0] != "auto":
                continue
            need = _number(task.get("TotalTimes"), 1) - _number(task.get("AchievedTimes"))
            if need <= 0:
                continue
            attempted[identity] = task
            title = _task_title(task)
            try:
                action = _run_medal_action(client, medal_id, task, need, read_tasks,
                                           allow_card_draw=allow_card_draw)
                if isinstance(action, dict):
                    if (typ == "farm_game_plant_fan_flower" and action.get("ok") is True
                            and action.get("stop_reason") and task.get("TaskID")
                            and type(action.get("harvested")) is int and action["harvested"] >= 0):
                        # 只在已收获的花全部计入勋章后，才允许下一轮使用新库存。
                        paused_farms[identity] = _number(task.get("AchievedTimes")) + action["harvested"]
                    message = action.get("msg") or action.get("message")
                    if isinstance(message, str) and message:
                        actions[identity] = message
            except QQError as exc:
                failures[identity] = f"{title}（{exc}）"

    run_main(initial)

    # 额外入口和主清单有时会返回同一任务，不重复提交或把额外奖励算入主清单。
    extra_auto = 0
    try:
        extra_rows = list(client.extra_tasks(medal_id)) if picked is None or picked else []
    except (QQError, AttributeError, TypeError):
        extra_rows = []
    extra_titles = Counter(_task_title(t) for t in extra_rows)
    main_ids = set(initial) | set(latest)
    extra_ids = set()
    extra_views = {}
    for index, task in enumerate(extra_rows, 1):
        identity = _task_identity(task)
        if identity in main_ids or identity in extra_ids:
            continue
        extra_ids.add(identity)
        typ = str(task.get("TaskType") or "").strip()
        if _task_done(task):
            continue
        if picked is not None and typ not in picked:
            continue
        extra_views[identity] = _task_view(task, allow_card_draw=allow_card_draw)
        capability, reason = _task_capability(task, allow_card_draw=allow_card_draw)
        title = _task_title(task)
        if extra_titles[title] > 1:
            # 同名的二次激励可能是不同任务。只显示本轮序号，避免输出凭据。
            title += f"（额外入口 {index}）"
        if capability != "auto":
            row = f"{title}（{reason}）"
            if capability == "paid":
                paid.append(row)
            elif capability == "unavailable":
                unavailable.append(row)
            else:
                manual.append(row)
            continue
        if typ not in REPORT_ONLY_TASK_TYPES:
            # Use the same verified page-visit flow for declared extra browse tasks.
            # Other extra actions stay visible until their own flow is supported.
            if not task.get("TaskID") or not _eligible_visit(task):
                reason = "此额外任务尚无可验证的 HTTP 执行流程"
                extra_views[identity].update(auto=False, capability="manual", reason=reason)
                manual.append(f"{title}（{reason}）")
                continue
            try:
                def read_extra():
                    return {_task_identity(row): row for row in client.extra_tasks(medal_id)}

                need = max(0, _number(task.get("TotalTimes"), 1)
                           - _number(task.get("AchievedTimes")))
                if not need:
                    continue
                _run_medal_action(client, medal_id, task, need, read_extra,
                                  allow_card_draw=allow_card_draw)
                current = read_extra().get(identity)
                if current is None or current.get("TaskType") != typ:
                    raise QQError("额外浏览任务回读发生变化，未确认完成")
                extra_views[identity] = _task_view(current, allow_card_draw=allow_card_draw)
                if _task_done(current):
                    extra_auto += 1
                    extra_messages.append(f"{title}已实际访问并由服务端确认完成")
                else:
                    extra_messages.append(f"{title}已实际访问，服务端进度 "
                                          f"{_number(current.get('AchievedTimes'))}/"
                                          f"{_number(current.get('TotalTimes'))}")
            except QQError as exc:
                extra_views[identity]["verified"] = False
                extra_failures[identity] = f"{title}（{exc}）"
            continue
        need = max(0, _number(task.get("TotalTimes"), 1)
                   - _number(task.get("AchievedTimes")))
        if not need:
            continue
        sent = 0
        original = task
        try:
            rounds = min(need, REPORT_MAX_ROUNDS)
            for n in range(rounds):
                ok, code = client.report_share(medal_id, task)
                if not ok:
                    if not sent:
                        raise QQError(_report_rejection(task, code))
                    break
                sent += 1
                if n + 1 >= rounds:
                    break
                time.sleep(SHARE_REPORT_INTERVAL)
                refreshed = list(client.extra_tasks(medal_id))
                current = next((t for t in refreshed
                                if _task_identity(t) == _task_identity(task)), None)
                if current is None or _task_done(current):
                    break
                if (str(current.get("TaskType") or "").strip() != typ
                        or _task_capability(current, allow_card_draw=allow_card_draw)[0] != "auto"):
                    break
                if _number(current.get("AchievedTimes")) <= _number(task.get("AchievedTimes")):
                    raise QQError("上报未计入任务进度，已停止继续上报")
                task = current
            refreshed = list(client.extra_tasks(medal_id))
            verified = next((t for t in refreshed
                             if _task_identity(t) == _task_identity(original)), None)
            if verified is None or verified.get("TaskType") != original.get("TaskType"):
                raise QQError("额外任务已变化，未确认完成")
            extra_views[identity] = _task_view(verified, allow_card_draw=allow_card_draw)
            if _task_done(verified):
                extra_auto += 1
                extra_messages.append(f"{title}：已上报 {sent} 次，服务端已确认完成")
            elif _number(verified.get("AchievedTimes")) > _number(original.get("AchievedTimes")):
                extra_messages.append(
                    f"{title}：已上报 {sent} 次，当前进度 "
                    f"{_number(verified.get('AchievedTimes'))}/"
                    f"{_number(verified.get('TotalTimes'))}")
            else:
                raise QQError("上报未被服务端计入任务进度")
        except QQError as exc:
            extra_views[identity]["verified"] = False
            extra_failures[identity] = f"{title}（{exc}）"

    verify_error = verify_tasks()
    followup_count = 0
    if not verify_error:
        # 一轮回读后可能新出现网页任务，或原先灰色的按钮已开放。只补一轮，
        # 只处理有稳定 ID、从未尝试过的免费浏览，不重放失败或未确认的动作。
        unlocked = {key: row for key, row in latest.items()
                    if row.get("TaskID") and key not in attempted and key not in extra_ids
                    and (key not in initial or (
                        not _task_done(initial[key])
                        and initial[key].get("TaskType") == row.get("TaskType")
                        and _task_capability(initial[key])[0] == "unavailable"))
                    and _eligible_visit(row)}
        previous = len(attempted)
        run_main(unlocked, followup=True)
        followup_count = len(attempted) - previous
        if followup_count:
            verify_error = verify_tasks()
    views = [_task_view(t, verified=not bool(verify_error), allow_card_draw=allow_card_draw)
             for t in latest.values()]
    auto_done = 0
    pending, pending_log, remaining, action_messages = [], [], [], []
    buckets = {"manual": manual, "paid": paid, "unavailable": unavailable}
    unmatched = set()
    blocked_visits = []
    for key, original in attempted.items():
        current = latest.get(key)
        if current is None or current.get("TaskType") != original.get("TaskType"):
            unmatched.add(key)
            if key not in failures:
                pending.append(_task_title(original))
                details = f"{actions[key]}。" if key in actions else ""
                pending_log.append(f"{_task_title(original)}（{details}回读时任务已变化，未确认完成）")
    for view in views:
        key = view["id"]
        if key in unmatched:
            continue
        if key in actions:
            view["action_message"] = actions[key]
            message = f"{view['name']}：{actions[key]}"
            if view["verified"] and view["need"] > 1:
                message += f"。勋章进度 {view['finish']}/{view['need']}"
            elif view["verified"] and _attempt_report_only(attempted[key]):
                message += "，勋章已完成" if view["done"] else "，勋章尚未完成"
            action_messages.append(message)
        if view["done"]:
            if key in attempted and not verify_error:
                failures.pop(key, None)
                auto_done += 1
                view["run_status"] = "completed"
            continue
        if key in attempted:
            # pending 保留原 API 的“尝试后未完成”口径，日志只补尚无单独说明的项目。
            pending.append(view["name"])
            if key in failures:
                view["run_status"] = "failed"
                view["reason"] = failures[key]
            else:
                view["run_status"] = "pending"
                if (key in paused_farms and view["verified"] and view["auto"]
                        and view["finish"] >= paused_farms[key]
                        and view["need"] == _number(attempted[key].get("TotalTimes"))
                        and view["url"] == _task_url(attempted[key])):
                    view["waiting_for_flowers"] = True
                if key in actions:
                    view["reason"] = actions[key]
                else:
                    pending_log.append(view["name"])
            continue
        if view["type"] == "sign_in" or (picked is not None and view["type"] not in picked):
            continue
        if view["auto"]:
            remaining.append(view["name"])
        else:
            if (view["capability"] == "unavailable" and view["type"] in REPORT_TASK_TYPES
                    and latest[key].get("TaskID") and key not in extra_ids
                    and (key not in initial or (
                        not _task_done(initial[key]) and initial[key].get("TaskType") == view["type"]
                        and _task_capability(initial[key])[0] == "unavailable"))):
                blocked_visits.append(key)
            buckets[view["capability"]].append(f"{view['name']}（{view['reason']}）")
    failed = [*failures.values(), *extra_failures.values()]
    unfinished = sum(1 for v in views if not v["done"])
    skipped = sum(1 for v in views if not v["done"] and v["id"] not in attempted
                  and v["type"] != "sign_in")
    return {
        "total": len(views), "done": sum(1 for v in views if v["done"]),
        "auto": auto_done + extra_auto, "fail": len(failed),
        "extra_auto": extra_auto, "extra_fail": len(extra_failures),
        "followup_count": followup_count,
        "seen_task_ids": sorted((seen | extra_ids) - latest.keys()),
        "blocked_visit_ids": blocked_visits,
        "skipped": skipped, "unfinished": unfinished,
        "unselected": sum(1 for v in views if not v["done"] and v["type"] != "sign_in"
                          and picked is not None and v["type"] not in picked),
        "remaining": remaining, "manual": manual, "paid": paid, "unavailable": unavailable,
        "failed": failed, "pending": pending, "pending_log": pending_log,
        "action_messages": action_messages + extra_messages,
        "free_pending": _free_pending_summary(views, extra_views.values(), picked),
        "verify_error": verify_error, "tasks": views, "card_pools": sorted(card_pools),
    }

# ---------------------------------------------------------------- 日志任务

class Task:
    def __init__(self):
        self.lock = threading.Lock()
        self.logs = []
        self.seq = 0
        self.running = False
        self.done = False
        self.summary = {}
        self.run_id = ""

    def log(self, level, msg):
        with self.lock:
            self.seq += 1
            self.logs.append({"id": self.seq, "l": level, "m": msg,
                              "t": time.strftime("%H:%M:%S")})

    def start(self):
        return self._start()

    def start_scheduled(self, config, on_finished):
        """绑定调度时选中的账号和歌手，将本轮结果交回当天的调度记录。"""
        return self._start(config, on_finished)

    def _start(self, config=None, on_finished=None):
        with self.lock:
            if self.running:
                return False
            # Capture the selected account before acknowledging this run. The
            # worker may wait for a refresh while the user switches accounts.
            config = deepcopy(load_music() if config is None else config)
            self.run_id = uuid.uuid4().hex
            self.running = True
            self.done = False
            self.logs = []
            self.seq = 0
            self.summary = {}
        try:
            threading.Thread(target=self._run, args=(config, on_finished), daemon=True).start()
        except Exception:
            with self.lock:
                self.running = False
            raise
        return True

    def _run(self, config=None, on_finished=None):
        with OPERATION_LOCK:
            self._run_locked(config, on_finished)

    def _run_locked(self, config=None, on_finished=None):
        result = {"music": {}}
        done = fail = skipped = 0
        try:
            mc = load_music() if config is None else config
            cookie = mc.get("cookie") or ""
            if not mc.get("sign_enable", True):
                self.log("info", "QQ 音乐签到开关关着，跳过")
                skipped += 1
            elif not cookie:
                self.log("warn", "QQ 音乐还没登录，跳过")
                skipped += 1
            else:
                try:
                    client = MusicClient(cookie)
                    st = client.sign_status()
                    if st["signed"]:
                        msg = f"今天已经签到过了（连续 {st['continue_days']} 天）"
                        self.log("info", f"QQ 音乐：{msg}")
                        result["music"] = {"ok": True, "msg": msg, **st,
                                           "at": int(time.time())}
                        skipped += 1
                    else:
                        ok, msg = client.sign()
                        self.log("success" if ok else "warn", f"QQ 音乐：{msg}")
                        result["music"] = {"ok": ok, "msg": msg, **st,
                                           "signed": ok, "at": int(time.time())}
                        done += 1 if ok else 0
                        fail += 0 if ok else 1
                except QQError as exc:
                    self.log("error", f"QQ 音乐：{exc}")
                    result["music"] = {"ok": False, "msg": str(exc), "at": int(time.time())}
                    fail += 1

            if not mc.get("moneytree_enable", True):
                self.log("info", "摇钱树普通签到开关关闭，跳过")
                skipped += 1
            elif not cookie:
                self.log("warn", "QQ 音乐还没登录，摇钱树普通签到跳过")
                skipped += 1
            else:
                tree = self._run_moneytree(cookie)
                result["moneytree"] = tree
                if tree.get("state") == "claimed" and tree.get("verified") is True:
                    readback = tree.get("readback") or {}
                    unit = {"water": "水滴", "coin": "金币"}.get(readback.get("unit"))
                    delta = readback.get("inventory_delta")
                    reward = f"，{unit} +{delta}" if unit and type(delta) is int and delta > 0 else ""
                    self.log("success", "摇钱树：普通免费签到到账已核实" + reward)
                    done += 1
                elif tree.get("state") == "unconfirmed" and tree.get("changed") is True:
                    self.log("warn", "摇钱树：签到请求已提交但结果未核实；不会重试")
                    fail += 1
                elif tree.get("state") == "error":
                    self.log("warn", f"摇钱树：{tree.get('msg') or '读取或签到失败'}")
                    fail += 1
                else:
                    reason = tree.get("reason") or tree.get("state") or "状态未确认"
                    self.log("info", f"摇钱树：{reason}，本次未提交签到")
                    skipped += 1

            if mc.get("auto_all_free", True) is True and cookie:
                gold = result["golden_egg"] = self._run_golden_egg(cookie)
                if gold.get("state") == "signed" and gold.get("verified") is True:
                    delta = (gold.get("readback") or {}).get("expected_coin_increase")
                    self.log("success", f"砸金蛋：普通免费签到已核实，金币 +{delta}")
                    done += 1
                elif gold.get("state") in ("unconfirmed", "error"):
                    self.log("warn", "砸金蛋：普通签到结果未确认，未重复提交")
                    fail += 1
                elif gold.get("state") == "already_signed":
                    self.log("info", "砸金蛋：当前 UTC 任务日已签到")
                    skipped += 1
                elif gold.get("state") == "all_days_signed":
                    self.log("info", "砸金蛋：七档普通签到均已领取")
                    skipped += 1
                else:
                    self.log("info", "砸金蛋：普通签到资格或金币奖励未核实，保留免费待办")
                    skipped += 1
                game = gold.get("game")
                if isinstance(game, dict):
                    result["golden_egg_game"] = game
                    if game.get("state") == "claimed" and game.get("verified") is True:
                        self.log("success", f"砸金蛋免费局：首份奖励已核实，金币 +{game.get('reward')}")
                        done += 1
                    elif game.get("state") in ("unconfirmed", "error"):
                        self.log("warn", "砸金蛋免费局：结果尚未确认，未重开或重复领奖")
                        fail += 1
                    else:
                        message = {"quota_exhausted": "今天的免费游戏次数已用完",
                                   "existing_game": "已有进行中牌局，本次未改动",
                                   "signin_unconfirmed": "普通签到结果未确认，本次未开局",
                                   "previous_submission": "当前任务日已有提交记录，未重开",
                                   "awaiting_ad_revive": "本次选中失败蛋，广告复活仍为免费待办，未放弃牌局"}
                        self.log("info", "砸金蛋免费局：" + message.get(game.get("state"),
                                 "免费资格或规则未核实，保留待办"))
                        skipped += 1

            if mc.get("auto_all_free", True) is True and cookie:
                luck = result["luckgod"] = self._run_luckgod(cookie)
                confirmed = sum(1 for action in luck.get("actions", [])
                                if action.get("verified") is True)
                if confirmed:
                    self.log("success", f"迎财神普通签到 {luck.get('signed', 0)} 次，"
                             f"免费抽取 {luck.get('draws', 0)} 次，金币 +{luck.get('reward', 0)}，均已核实")
                    done += confirmed
                if luck.get("state") in ("unconfirmed", "error", "previous_submission"):
                    self.log("warn", "迎财神存在结果未确认或未结束的提交，未重复执行")
                    fail += 1
                elif luck.get("state") == "completed":
                    if not confirmed:
                        self.log("info", "迎财神普通签到已完成，已有免费抽取次数已用完")
                        skipped += 1
                else:
                    self.log("info", "迎财神剩余免费任务待后续核验或接续，未使用广告或金币次数")
                    skipped += 1

            if mc.get("auto_all_free", True) is True and cookie:
                rain = result["redpacket_rain"] = self._run_redpacket_rain(cookie)
                reconciled = [row for row in rain.get("reconciled", []) if row.get("verified") is True]
                if reconciled:
                    amount = sum(row.get("reward", 0) for row in reconciled)
                    self.log("success", f"红包雨此前延迟到账的 {amount} 金币已补核验，未重复游戏或领奖")
                    done += len(reconciled)
                confirmed = sum(1 for action in rain.get("actions", [])
                                if action.get("verified") is True)
                if confirmed:
                    self.log("success", f"红包雨已核实 {confirmed} 局的扣次与奖励，"
                             f"金币 +{rain.get('reward', 0)}")
                    done += confirmed
                if rain.get("pending_coin_increase", 0):
                    self.log("warn", f"红包雨游戏已结算，另有 {rain.get('pending_coin_increase')} 金币"
                             "响应与到账存在差额，未重发结算")
                if rain.get("state") in ("unconfirmed", "error", "previous_submission"):
                    self.log("warn", "红包雨存在结果未确认或未结束的提交，未重复开局或领奖")
                    fail += 1
                elif not confirmed or rain.get("state") == "batch_limit":
                    messages = {"quota_exhausted": "红包雨当前时段的已有免费次数已用完",
                                "not_available": "红包雨当前没有已核实的免费资格",
                                "batch_limit": "红包雨本批次已核实，剩余免费次数待接续"}
                    self.log("info", messages.get(rain.get("state"),
                             "红包雨免费资格或游戏规则尚未核实，保留待办"))
                    skipped += 1

            # 乐迷勋章：逐枚签到，单枚失败不影响其他勋章
            discovered_pools, pool_errors = [], []
            if not mc.get("medal_enable", True):
                self.log("info", "乐迷勋章开关关着，跳过")
                skipped += 1
                if mc.get("card_pool_enable", True) and cookie:
                    # 歌词卡开关独立于勋章签到；这里只读发现已选歌手的卡池。
                    try:
                        discovered_pools, pool_errors = self._discover_card_pools(
                            cookie, mc.get("medal_selected_ids"))
                    except QQError as exc:
                        pool_errors.append(str(exc))
            elif not cookie:
                self.log("warn", "QQ 音乐还没登录，乐迷勋章跳过")
                skipped += 1
            else:
                medal = self._run_medals(cookie, mc.get("medal_tasks_enable", True),
                                         None if mc.get("auto_all_free", True) else mc.get("medal_task_types"),
                                         mc.get("medal_selected_ids"),
                                         allow_card_draw=mc.get("card_draw_enable", False) is True,
                                         allow_farm_harvest=mc.get("farm_harvest_enable") is True,
                                         farm_rewards=mc.get("farm_rewards_enable", True) is True,
                                         monthly_rewards=mc.get("auto_all_free", True) is True)
                if medal:
                    result["medal"] = medal
                    done += medal.get("done", 0)
                    fail += medal.get("fail", 0)
                    skipped += medal.get("skipped", 0)

            # 歌词卡签到独立运行；全部免费模式还会处理已验证的免费访问和卡牌游戏。
            pools = sorted(set(((result.get("medal") or {}).get("card_pools") or [])
                               + discovered_pools))
            if not mc.get("card_pool_enable", True):
                if pools:
                    self.log("info", "抽卡页任务开关关着，跳过")
                skipped += 1 if pools else 0
            elif not cookie:
                self.log("warn", "QQ 音乐还没登录，抽卡页跳过")
                skipped += 1 if pools else 0
            elif pools or pool_errors:
                card = self._run_card_pools(
                    cookie, pools, discovery_errors=pool_errors,
                    play_miner=(mc.get("auto_all_free", True)
                                and mc.get("medal_enable", True)
                                and mc.get("medal_tasks_enable", True)),
                    play_free_games=(mc.get("auto_all_free", True)
                                     and mc.get("medal_enable", True)
                                     and mc.get("medal_tasks_enable", True)))
                result["card_pool"] = card
                done += card.get("done", 0)
                fail += card.get("fail", 0)
                skipped += card.get("skipped", 0)

            # 抽奖球与家族周奖励：只消耗账号已有的免费额度，不购买也不换球。
            targets = [str(x) for x in (mc.get("medal_selected_ids") or [])
                       if str(x).strip()] if isinstance(mc.get("medal_selected_ids"), list) else []
            if not cookie or not targets:
                pass
            else:
                if mc.get("lottery_enable", True):
                    lot = self._run_lottery(cookie, targets)
                    result["lottery"] = lot
                    done += lot.get("done", 0)
                    fail += lot.get("fail", 0)
                    skipped += lot.get("skipped", 0)
                else:
                    self.log("info", "乐迷抽抽乐开关关着，跳过")
                if mc.get("redpack_enable", True):
                    pack = self._run_redpack(cookie, targets)
                    result["redpack"] = pack
                    done += pack.get("done", 0)
                    fail += pack.get("fail", 0)
                    skipped += pack.get("skipped", 0)
                else:
                    self.log("info", "荣誉榜红包开关关着，跳过")
                family_id = str(mc.get("family_id") or "").strip()
                if mc.get("family_enable", True):
                    if family_id:
                        fam = self._run_family(cookie, targets, family_id)
                        result["family"] = fam
                        done += fam.get("done", 0)
                        fail += fam.get("fail", 0)
                        skipped += fam.get("skipped", 0)
                    else:
                        self.log("info", "家族奖励：还没填家族 ID（家族页分享链接里的 family_id），跳过")
                else:
                    self.log("info", "家族奖励开关关着，跳过")
        except Exception as exc:  # noqa: BLE001
            self.log("error", f"出了点意外：{exc}")
            result["error"] = str(exc)
        finally:
            # 不将额外入口、已撤下任务的编号放入状态 API 和日志。仅调度回调需要这些信息。
            rows = (result.get("medal") or {}).get("medals") or []
            review_rows = [dict(row) for row in rows] if on_finished else []
            for row in rows:
                row.pop("seen_task_ids", None)
                row.pop("blocked_visit_ids", None)
            save_state({**load_state(), **result, "fetched_at": int(time.time()),
                        "last_run_id": self.run_id})
            self.log("info", f"本次完成 {done} · 失败 {fail} · 跳过 {skipped}")
            summary = {**result, "done": done, "fail": fail, "skipped": skipped}
            if on_finished is not None:
                try:
                    on_finished(self.run_id, {**summary, "medal": {"medals": review_rows}})
                except Exception:
                    self.log("warn", "定时结果记录失败，未安排后续补做，主任务不会自动重跑。")
            with self.lock:
                # 签到和摇钱树没有子计数，桌面不能通过累加部分子模块重建总数。
                self.summary = summary
                self.running = False
                self.done = True

    def _run_lottery(self, cookie: str, medal_ids: list[str]) -> dict:
        """乐迷抽抽乐：只用已有抽奖球，逐次回读确认。"""
        from modules.qq_tasks.medal_lottery import LotteryError, play_free_lottery
        client = MusicClient(cookie)
        done = fail = skipped = played = 0
        rows = []
        for mid in medal_ids:
            try:
                result = play_free_lottery(client, mid)
            except QQError as exc:
                self.log("warn", f"乐迷抽抽乐 {mid}：{exc}")
                fail += 1
                rows.append({"medal_id": mid, "ok": False, "error": str(exc),
                             "changed": getattr(exc, "changed", False) is True,
                             "readback": getattr(exc, "readback", {})})
                continue
            except LotteryError as exc:
                self.log("warn", f"乐迷抽抽乐 {mid}：{exc}")
                fail += 1
                rows.append({"medal_id": mid, "ok": False, "error": str(exc)})
                continue
            rows.append({"medal_id": mid, **result})
            played += result.get("played", 0)
            if result.get("played"):
                self.log("success", f"乐迷抽抽乐 {mid}：{result['msg']}")
                done += 1
            else:
                self.log("info", f"乐迷抽抽乐 {mid}：{result['msg']}")
                skipped += 1
        return {"ok": fail == 0, "rows": rows, "played": played,
                "done": done, "fail": fail, "skipped": skipped,
                "at": int(time.time())}

    def _run_moneytree(self, cookie: str) -> dict:
        """Run the isolated, verified ordinary money-tree sign-in once."""
        from modules.qq_tasks.moneytree_actions import (MoneyTreeError,
                                                         perform_free_sign_in)
        try:
            result = perform_free_sign_in(MusicClient(cookie))
            if not isinstance(result, dict):
                raise MoneyTreeError("摇钱树返回状态无效")
            return {**result, "at": int(time.time())}
        except (QQError, MoneyTreeError) as exc:
            return {"state": "error", "changed": getattr(exc, "changed", False) is True,
                    "verified": False, "msg": str(exc), "at": int(time.time())}

    def _run_golden_egg(self, cookie: str) -> dict:
        from modules.qq_tasks.golden_egg import GoldenEggError, perform_free_sign_in
        from modules.qq_tasks.golden_egg_game import perform_free_game
        try:
            client = MusicClient(cookie)
            result = perform_free_sign_in(client)
            if not isinstance(result, dict):
                raise GoldenEggError("金蛋返回状态未确认")
            result = {**result, "at": int(time.time())}
            if result.get("state") == "unconfirmed":
                result["game"] = {"state": "signin_unconfirmed", "verified": False,
                                  "changed": False, "reward": 0}
                return result
            try:
                game = perform_free_game(client)
                if not isinstance(game, dict):
                    raise GoldenEggError("金蛋免费局返回状态未确认")
                result["game"] = game
            except (QQError, GoldenEggError, OSError):
                result["game"] = {"state": "error", "verified": False,
                                  "reward": 0, "msg": "金蛋免费局结果未确认"}
            return result
        except (QQError, GoldenEggError, OSError) as exc:
            return {"state": "error", "changed": getattr(exc, "changed", False) is True,
                    "verified": False, "msg": "金蛋读取或签到结果未确认", "at": int(time.time())}

    def _run_luckgod(self, cookie: str) -> dict:
        from modules.qq_tasks.golden_egg import GoldenEggError
        from modules.qq_tasks.luckgod import perform_free_tasks
        try:
            result = perform_free_tasks(MusicClient(cookie))
            if not isinstance(result, dict):
                raise GoldenEggError("迎财神结果未确认")
            return {**result, "at": int(time.time())}
        except (QQError, GoldenEggError, OSError):
            return {"state": "error", "verified": False, "actions": [],
                    "signed": 0, "draws": 0, "reward": 0,
                    "msg": "迎财神读取或执行结果未确认", "at": int(time.time())}

    def _run_redpacket_rain(self, cookie: str) -> dict:
        from modules.qq_tasks.golden_egg import GoldenEggError
        from modules.qq_tasks.redpacket_rain import perform_free_tasks
        try:
            result = perform_free_tasks(MusicClient(cookie))
            if not isinstance(result, dict):
                raise GoldenEggError("红包雨结果未确认")
            return {**result, "at": int(time.time())}
        except (QQError, GoldenEggError, OSError):
            return {"state": "error", "verified": False, "actions": [],
                    "played": 0, "reward": 0, "msg": "红包雨读取或执行结果未确认",
                    "at": int(time.time())}

    def _run_redpack(self, cookie: str, medal_ids: list[str]) -> dict:
        """荣誉榜抢红包：只在有剩余次数时抢可抢红包。"""
        from modules.qq_tasks.red_pack import RedPackError, grab_red_packs
        client = MusicClient(cookie)
        done = fail = skipped = total = 0
        rows = []
        for mid in medal_ids:
            try:
                result = grab_red_packs(client, mid)
            except (QQError, RedPackError) as exc:
                self.log("warn", f"荣誉榜红包 {mid}：{exc}")
                fail += 1
                partial = getattr(exc, "partial", {})
                confirmed = len(partial.get("grabbed") or [])
                total += confirmed
                done += int(confirmed > 0)
                rows.append({"medal_id": mid, **partial, "ok": False, "error": str(exc)})
                continue
            rows.append({"medal_id": mid, **result})
            total += len(result.get("grabbed") or [])
            if result.get("grabbed"):
                self.log("success", f"荣誉榜红包 {mid}：{result['msg']}")
                done += 1
            else:
                self.log("info", f"荣誉榜红包 {mid}：{result['msg']}")
                skipped += 1
        return {"ok": fail == 0, "rows": rows, "grabbed": total,
                "done": done, "fail": fail, "skipped": skipped,
                "at": int(time.time())}

    def _run_family(self, cookie: str, medal_ids: list[str], family_id: str) -> dict:
        """家族周荣誉值阶梯奖励：按从后往前（高档次优先）领取。"""
        from modules.qq_tasks.family_rewards import FamilyError, claim_family_rewards
        client = MusicClient(cookie)
        done = fail = skipped = 0
        rows = []
        for mid in medal_ids:
            try:
                result = claim_family_rewards(client, mid, family_id=family_id)
            except (QQError, FamilyError) as exc:
                self.log("warn", f"家族奖励 {mid}：{exc}")
                fail += 1
                rows.append({"medal_id": mid, "ok": False, "error": str(exc)})
                continue
            rows.append({"medal_id": mid, **result})
            if result.get("claimed"):
                self.log("success", f"家族奖励 {mid}：{result['msg']}")
                done += 1
            else:
                self.log("info", f"家族奖励 {mid}：{result['msg']}")
                skipped += 1
        return {"ok": fail == 0, "rows": rows, "family_id": family_id,
                "done": done, "fail": fail, "skipped": skipped,
                "at": int(time.time())}

    def _run_medals(self, cookie: str, tasks_enable: bool = True, selected=None,
                    medal_ids=None, *, allow_card_draw: bool = False,
                    allow_farm_harvest=False, farm_rewards=False, monthly_rewards=False) -> dict:
        try:
            client = MusicClient(cookie)
            client.allow_farm_harvest = allow_farm_harvest is True
            medals = client.medals()
        except QQError as exc:
            self.log("error", f"乐迷勋章：{exc}")
            return {"ok": False, "error": str(exc), "medals": [],
                    "done": 0, "fail": 1, "skipped": 0, "at": int(time.time())}
        if not medals:
            self.log("warn", "乐迷勋章：账号下没有勋章")
            return {"ok": True, "signed": 0, "total": 0, "medals": [],
                    "done": 0, "fail": 0, "skipped": 1, "at": int(time.time())}

        all_total = len(medals)
        all_medals = list(medals)
        prev_medals = {str(x.get("id")): x
                       for x in ((load_state().get("medal") or {}).get("medals") or [])
                       if x.get("id") is not None}

        def unselected_view(m: dict) -> dict:
            """未勾选的勋章：沿用上次刷新到的状态，只标记「未选」，不发任何请求。"""
            row = dict(m)
            old = prev_medals.get(str(row.get("id"))) or {}
            for k in ("signed", "continue_days", "sign_number", "task_total",
                      "task_done", "task_auto", "task_skipped", "tasks", "msg"):
                if k in old:
                    row[k] = old[k]
            row["unselected"] = True
            return row

        wanted = None
        if isinstance(medal_ids, (list, tuple, set)):
            wanted = {str(x) for x in medal_ids if str(x or "").strip()}
            picked = [m for m in all_medals if str(m.get("id")) in wanted]
            if not picked:
                self.log("info", "乐迷勋章：没有勾选任何勋章/歌手，跳过")
                out = [unselected_view(m) for m in all_medals]
                return {"ok": True, "signed": sum(1 for m in out if m.get("signed")),
                        "total": len(out), "medals": out, "all_total": all_total,
                        "done": 0, "fail": 0, "skipped": 1,
                        "at": int(time.time())}
            if len(picked) < all_total:
                self.log("info", f"乐迷勋章：按选择只处理 {len(picked)}/{all_total} 枚")
            medals = picked

        done = fail = skipped = 0
        card_pools = set()
        farm_checked = set()
        for i, m in enumerate(medals):
            mid = m["id"]
            name = m.get("name") or f"勋章 {mid}"
            try:
                st = client.medal_status(mid)
                m.update(st)
                if st["signed"]:
                    self.log("info", f"{name}：今天已经签到过了")
                    skipped += 1
                    m["msg"] = "今天已经签到过了"
                else:
                    st = client.medal_sign(mid)
                    m.update(st)
                    if st.get("already"):
                        self.log("info", f"{name}：{st['msg']}")
                        skipped += 1
                    elif st.get("signed"):
                        self.log("success", f"{name}：{st['msg']}")
                        done += 1
                    else:
                        self.log("warn", f"{name}：{st['msg']}")
                        skipped += 1
                    if i < len(medals) - 1:
                        time.sleep(random.uniform(1.2, 2.4))
            except QQError as exc:
                self.log("warn", f"{name}：{exc}")
                m["msg"] = str(exc)
                m["error"] = str(exc)
                fail += 1

            if tasks_enable:
                try:
                    tr = complete_medal_tasks(client, mid, selected,
                                              allow_card_draw=allow_card_draw)
                    extra_done, extra_fail = tr.get("extra_auto", 0), tr.get("extra_fail", 0)
                    main_done = tr["auto"] - extra_done
                    main_fail = tr["fail"] - extra_fail
                    m.update({"task_total": tr["total"], "task_done": tr["done"],
                              "task_auto": main_done, "task_skipped": tr["skipped"],
                              "task_fail": main_fail, "extra_auto": extra_done, "extra_fail": extra_fail,
                              "tasks": tr["tasks"], "task_verified": not bool(tr["verify_error"]),
                              "seen_task_ids": tr.get("seen_task_ids", []),
                              "blocked_visit_ids": tr.get("blocked_visit_ids", []),
                              "task_pending": tr["pending"], "task_failed": tr["failed"],
                              "free_pending": tr.get("free_pending", {}),
                              "task_error": tr["verify_error"]})
                    done += tr["auto"]
                    fail += tr["fail"]
                    skipped += tr["skipped"]
                    card_pools.update(tr.get("card_pools") or [])
                    detail = f"{name}：勋章任务 {tr['done']}/{tr['total']}，本次新增 {main_done} 项"
                    if tr["unfinished"]:
                        detail += f"，未完成 {tr['unfinished']} 项，其中跳过 {tr['skipped']} 项、失败 {main_fail} 项"
                    self.log("info", detail)
                    free_pending = tr.get("free_pending") or {}
                    if free_pending.get("total"):
                        self.log("info", f"{name}还有免费待办 {free_pending['total']} 项"
                                 f"（勋章 {len(free_pending['main'])} 项、额外入口 {len(free_pending['extra'])} 项，"
                                 f"其中 {free_pending['client_required']} 项客户端流程尚未接入 HTTP 执行器）")
                    if extra_done or extra_fail:
                        self.log("info", f"{name}：额外任务完成 {extra_done} 项、失败 {extra_fail} 项，不计入勋章任务总数")
                    if tr.get("followup_count"):
                        self.log("info", f"{name}：回读后补做了 {tr['followup_count']} 项新开放的免费浏览任务")
                    for message in tr.get("action_messages", []):
                        self.log("info", f"{name}：{message}")
                    if monthly_rewards and not tr["verify_error"]:
                        from .promotion_rewards import Error as PromotionRewardError, claim_earned_rewards
                        task_types = _selected_task_types(selected)
                        promotion = [row for row in tr["tasks"]
                                     if row.get("type") == "mp_reward_light" and row.get("free") is True]
                        if (len(promotion) == 1 and
                                (task_types is None or "mp_reward_light" in task_types)):
                            try:
                                resource = claim_earned_rewards(client, mid, promotion[0])
                                m["promotion_rewards"] = resource
                                # Resource claims do not change the medal's task counters.
                                done += sum(receipt["reward_verified"] is True
                                            for receipt in resource.get("receipts", []))
                                fail += int(not resource["ok"])
                                self.log("info" if resource["ok"] else "warn",
                                         f"{name}：{resource['msg']}，独唱推广勋章进度另行核对")
                            except (PromotionRewardError, OSError) as exc:
                                code = getattr(exc, "error_code", None)
                                detail = f"（code={code}）" if type(code) is int else ""
                                m["promotion_rewards"] = {"ok": False, "reward_verified": False,
                                                          "error_code": code}
                                self.log("warn", f"{name}：电力值奖励状态或领取未确认{detail}，未重试")
                                fail += int(getattr(exc, "error_source", None) != "request")
                    if farm_rewards and not tr["verify_error"]:
                        from .farm_signin import run_selected_rewards
                        rewards = run_selected_rewards(client, tr["tasks"], selected, farm_checked)
                        if rewards:
                            m["farm_rewards"] = rewards
                            done += rewards["done"]
                            fail += rewards["fail"]
                            for level, message in rewards["logs"]:
                                self.log(level, f"{name}：{message}")
                    if monthly_rewards and tr["tasks"] and not tr["verify_error"]:
                        from .monthly_box import claim_available
                        box = claim_available(client, mid)
                        if box["state"] != "skipped":
                            m["monthly_box"] = box
                            claimed = box.get("verified") is True and box["state"] == "claimed"
                            error = box["state"] in ("error", "unconfirmed")
                            done += int(claimed)
                            fail += int(error)
                            self.log("success" if claimed else "warn" if error else "info",
                                     f"{name}：{box['msg']}")
                    # 每项独立保留，避免只显示前六项或将全部失败挤在一行。
                    for level, label, key in (
                        ("info", "已选任务未完成", "remaining"),
                        ("warn", "处理失败", "failed"),
                        ("info", "已处理但任务尚未完成", "pending_log" if "pending_log" in tr else "pending"),
                        ("info", "当前自动流程未完成", "manual"),
                        ("info", "付费任务已跳过", "paid"),
                        ("info", "任务暂未开放", "unavailable"),
                    ):
                        for detail in tr.get(key, []):
                            self.log(level, f"{name}：{label} {detail}")
                    if tr.get("verify_error"):
                        self.log("warn", f"{name}：任务状态核对失败 {tr['verify_error']}"
                                         f"（保留上次确认进度，不记为完成，请稍后刷新）")
                    if tr["unselected"]:
                        self.log("info", f"{name}：未勾选 {tr['unselected']} 项")
                except QQError as exc:
                    self.log("warn", f"{name}：任务处理失败 {exc}")
                    m.update(task_verified=False, task_error=str(exc))
                    fail += 1

            elif load_music().get("card_pool_enable", True):
                # 抽卡页签到开关独立于勋章任务开关，仍只读发现对应卡池。
                try:
                    card_pools.update(_pool_id(t) for t in client.task_list(mid) if _pool_id(t))
                except QQError as exc:
                    self.log("warn", f"{name}：卡池入口读取失败 {exc}")

            if tasks_enable and monthly_rewards:
                # 签到完成不代表其广告加奖已领取。欧气盲盒只使用真实已有票。
                from .blind_box import BlindBoxError, claim_free_medal_box
                from .free_status import daily_guard_status, medal_box_task_status
                activity = m["free_activity"] = {}
                try:
                    activity["daily_guard"] = daily_guard_status(client, mid)
                    self.log("info", f"{name}：{activity['daily_guard']['msg']}")
                except (QQError, BlindBoxError):
                    activity["daily_guard"] = {"verified": False, "error": "每日守护广告奖励回读失败"}
                    self.log("warn", f"{name}：每日守护广告奖励回读失败，保留待核对")
                try:
                    activity["blind_progress"] = progress = medal_box_task_status(client, mid, m.get("tasks"))
                    self.log("info" if progress["verified"] else "warn", f"{name}：{progress['msg']}")
                except (QQError, BlindBoxError):
                    activity["blind_progress"] = {"verified": False, "error": "欧气盲盒内部阶段回读失败"}
                    self.log("warn", f"{name}：欧气盲盒内部阶段回读失败，票数和领取仍单独核对")
                try:
                    activity["blind"] = box = claim_free_medal_box(client, mid)
                    self.log("info" if box.get("ok") else "warn", f"{name}：{box['msg']}")
                except (QQError, BlindBoxError, OSError):
                    activity["blind"] = {"verified": False, "error": "欧气盲盒资格或提交状态未确认"}
                    self.log("warn", f"{name}：欧气盲盒资格或提交状态未确认，未重试")

            if not m.get("name"):
                m["name"] = f"勋章 {mid}"

        picked_ids = {str(m.get("id")) for m in medals}
        out = [m if str(m.get("id")) in picked_ids else unselected_view(m)
               for m in all_medals]
        signed = sum(1 for m in out if m.get("signed"))
        total = len(out)
        picked_signed = sum(m.get("signed") is True for m in medals)
        self.log("info", f"乐迷勋章：所选歌手今天已签到 {picked_signed}/{len(medals)} 枚")
        return {"ok": True, "signed": signed, "total": total, "medals": out,
                "all_total": all_total, "card_pools": sorted(card_pools),
                "done": done, "fail": fail, "skipped": skipped,
                "at": int(time.time())}

    def _discover_card_pools(self, cookie: str, medal_ids=None) -> tuple[list[str], list[str]]:
        """勋章签到关闭时，只读发现所选歌手卡池，不发签到或任务写请求。"""
        client = MusicClient(cookie)
        medals = client.medals()
        wanted = ({str(x) for x in medal_ids} if isinstance(medal_ids, (list, tuple, set))
                  else None)
        pools, errors = set(), []
        for medal in medals:
            mid = str(medal.get("id") or "")
            if not mid or (wanted is not None and mid not in wanted):
                continue
            try:
                pools.update(_pool_id(t) for t in client.task_list(mid) if _pool_id(t))
            except QQError:
                errors.append(f"{medal.get('name') or '所选歌手'}：歌词卡入口读取失败")
        return sorted(pools), errors

    def _run_card_pools(self, cookie: str, pools: list[str], *, discovery_errors=None,
                        play_free_games: bool = False, play_miner: bool = False) -> dict:
        """每日签到和免费游戏，星光矿工只使用 HTTP 数值实现。"""
        client = MusicClient(cookie)
        errors = list(discovery_errors or [])
        result = {"pools": [], "done": 0, "fail": len(errors), "skipped": 0, "pending": 0,
                  "discovery_errors": errors}
        for error in errors:
            self.log("warn", error)
        for pool in pools:
            row = {"pool": pool, "signin": None, "visits": None, "flip": None,
                   "match": None, "miner": None, "blind": None, "collect": None, "status": None}
            try:
                row["signin"] = client.card_pool_signin(pool)
                if row["signin"].get("already"):
                    self.log("info", f"抽卡页 {pool}：今天已签到")
                    result["skipped"] += 1
                else:
                    self.log("success", f"抽卡页 {pool}："
                                        f"{row['signin'].get('msg') or '签到完成'}")
                    result["done"] += 1
                time.sleep(random.uniform(1.0, 2.0))
            except QQError as exc:
                row["signin"] = {"ok": False, "error": str(exc)}
                self.log("warn", f"抽卡页 {pool}：签到失败 {exc}")
                result["fail"] += 1
            if play_free_games:
                try:
                    row["visits"] = client.complete_card_pool_visits(pool)
                    visits = row["visits"]
                    confirmed = visits.get("done", 0)
                    result["done"] += confirmed
                    result["pending"] += visits.get("pending", 0)
                    if visits.get("ok") is not True:
                        result["fail"] += 1
                    elif not confirmed and not visits.get("attempted") and not visits.get("pending"):
                        result["skipped"] += 1
                    level = ("warn" if not visits.get("ok") or visits.get("pending")
                             else "success" if confirmed else "info")
                    self.log(level, f"抽卡页 {pool}："
                                    f"{visits.get('msg') or '免费访问任务状态已核对'}")
                except QQError as exc:
                    row["visits"] = {"ok": False, "error": str(exc)}
                    self.log("warn", f"抽卡页 {pool}：{exc}")
                    result["fail"] += 1
                from .blind_box import BlindBoxError, claim_free_card_box
                from .card_tasks import CardTaskError
                try:
                    row["blind"] = box = claim_free_card_box(client, pool)
                    result["done"] += int(box.get("reward_verified") is True)
                    result["pending"] += int(box.get("changed") is True
                                              and box.get("reward_verified") is not True)
                    self.log("success" if box.get("reward_verified") else "info"
                             if box.get("ok") else "warn", f"抽卡页 {pool}：{box['msg']}")
                except (QQError, BlindBoxError, CardTaskError, OSError):
                    row["blind"] = {"ok": False, "error": "歌词卡盲盒资格或提交状态未确认"}
                    self.log("warn", f"抽卡页 {pool}：歌词卡盲盒资格或提交状态未确认，未重试")
                try:
                    row["flip"] = client.flip_card_challenge(pool)
                    flip = row["flip"]
                    self.log("success" if flip.get("played") else "info",
                             f"抽卡页 {pool}：{flip.get('msg') or '免费翻卡状态已核对'}")
                    result["done"] += 1 if flip.get("played") else 0
                    result["skipped"] += 0 if flip.get("played") else 1
                except QQError as exc:
                    row["flip"] = {"ok": False, "error": str(exc)}
                    self.log("warn", f"抽卡页 {pool}：{exc}")
                    result["fail"] += 1
                try:
                    row["match"] = client.match_card_challenge(pool)
                    match = row["match"]
                    confirmed = (match.get("played") and match.get("verified") is True
                                 and match.get("cleared") is True and match.get("ok") is True)
                    if confirmed:
                        result["done"] += 1
                    elif match.get("played") or match.get("pending"):
                        result["pending"] += 1
                    else:
                        result["skipped"] += 1
                    if match.get("ok") is not True:
                        result["fail"] += 1
                    level = ("success" if confirmed else "warn" if match.get("played")
                             or match.get("pending") or match.get("ok") is not True else "info")
                    self.log(level, f"抽卡页 {pool}："
                                    f"{match.get('msg') or '卡了个卡免费状态已核对'}")
                except QQError as exc:
                    changed = getattr(exc, "changed", False) is True
                    row["match"] = {"ok": False, "error": str(exc), "changed": changed,
                                    "readback": getattr(exc, "readback", {})}
                    self.log("warn", f"抽卡页 {pool}：{exc}")
                    result["fail"] += 1
                    result["pending"] += int(changed)
                if play_miner:
                    try:
                        miner = row["miner"] = client.miner_challenge(pool)
                        confirmed = (miner.get("played") and miner.get("verified") is True
                                     and miner.get("settled") is True and miner.get("ok") is True)
                        result["done"] += int(bool(confirmed))
                        pending = bool(not confirmed and (miner.get("played") or miner.get("pending")))
                        result["pending"] += int(pending)
                        result["skipped"] += int(not miner.get("played") and not pending)
                        result["fail"] += int(miner.get("ok") is not True)
                        self.log("success" if confirmed else "warn" if pending
                                 or miner.get("ok") is not True else "info",
                                 f"抽卡页 {pool}：{miner.get('msg') or '星光矿工状态已核对'}")
                    except QQError as exc:
                        changed = getattr(exc, "changed", False) is True
                        readback = getattr(exc, "readback", {})
                        confirmed_games = readback.get("games_confirmed", 0) if isinstance(readback, dict) else 0
                        confirmed_games = confirmed_games if type(confirmed_games) is int and confirmed_games > 0 else 0
                        row["miner"] = {"ok": False, "error": str(exc), "changed": changed,
                                        "played": confirmed_games, "readback": readback}
                        result["done"] += int(confirmed_games > 0)
                        result["fail"] += 1
                        result["pending"] += int(changed)
                        self.log("warn", f"抽卡页 {pool}：{exc}")
            else:
                row["flip"] = {"ok": False, "manual": True,
                               "reason": "开启全部免费任务后可自动使用免费翻卡次数"}
            if play_free_games:
                from .free_status import card_pool_status
                from .card_collect import CollectError, claim_available as claim_collect_rewards
                from .card_tasks import CardTaskError
                try:
                    collect = row["collect"] = claim_collect_rewards(client, pool)
                    result["done"] += len(collect["claimed"])
                    result["pending"] += collect["pending"]
                    result["fail"] += int(collect["ok"] is not True)
                    self.log("warn" if collect["ok"] is not True else
                             "success" if collect["claimed"] else "info",
                             f"抽卡页 {pool}：{collect['msg']}")
                except (QQError, CollectError, CardTaskError, OSError):
                    row["collect"] = {"ok": False, "error": "歌词卡收集奖励读取或核验失败"}
                    self.log("warn", f"抽卡页 {pool}：收集奖励读取或核验失败，未重复领取")
                    result["fail"] += 1
                try:
                    status = row["status"] = card_pool_status(
                        client, pool, executions={"match": row["match"], "miner": row["miner"]})
                    self.log("info", f"抽卡页 {pool}：免费任务进度 {status['free_done']}/{status['free_total']}"
                             f"，仍有 {status['free_remaining']} 项未完成或待核对")
                    for item in status["tasks"]:
                        if item["free"] and not item["done"]:
                            progress = (f"{item['finish']}/{item['need']}"
                                        if item["need"] else "专用游戏进度")
                            self.log("info", f"抽卡页 {pool}待办 {item['name']}（{progress}），{item['reason']}")
                    for error in status["errors"]:
                        self.log("warn", f"抽卡页 {pool}：{error}")
                    collect = status.get("collect") or {}
                    if collect.get("claimable"):
                        self.log("info", f"抽卡页 {pool}：仍有 {collect['claimable']} 项收集奖励可领取，详见领奖结果及核验限制")
                except (QQError, BlindBoxError, CardTaskError):
                    row["status"] = {"ok": False, "verified": False, "error": "歌词卡完整任务回读失败"}
                    self.log("warn", f"抽卡页 {pool}：完整任务回读失败，未确认全部完成")
            result["pools"].append(row)
        result["free_remaining"] = sum((r.get("status") or {}).get("free_remaining", 0)
                                         for r in result["pools"])
        result["status_verified"] = bool(result["pools"]) and all(
            (r.get("status") or {}).get("verified") is True for r in result["pools"])
        result["at"] = int(time.time())
        return result

TASK = Task()

# ---------------------------------------------------------------- 快捷登录

def _verify_music(cookie: str) -> tuple[bool, str]:
    ck = parse_cookie(cookie)
    if not music_ready(cookie):
        return False, ""
    try:
        MusicClient(cookie).medals()  # 只读验证；字段齐全不代表登录态尚未过期。
    except QQError:
        return False, ""
    return True, str(ck.get("uin") or ck.get("wxuin") or "")

def _save_music_login(cookie: str, who: str):
    from modules.account_center import cookies as cookie_accounts
    identity = str(who or "").strip()
    cookie_accounts.save_login_account(
        "qq_music", {"cookie": norm_cookie(cookie)},
        name=(f"QQ 音乐 {identity}" if identity else "QQ 音乐账号"),
        identity=identity, source="login")

def _bind_login():
    from app import quick_login
    ms = quick_login.PLATFORMS.get("qq_music")
    if ms is not None:
        ms["verify"] = _verify_music
        ms["save"] = _save_music_login

def _session(which: str = "music"):
    _bind_login()
    from app import quick_login
    return quick_login.get("qq_music")

def login_start(which: str) -> bool:
    return _session(which).start()

def login_grab(which: str) -> dict:
    return _session(which).grab()

def login_snapshot(which: str) -> dict:
    return _session(which).snapshot()

_bind_login()
