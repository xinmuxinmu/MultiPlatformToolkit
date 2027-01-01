"""One ordinary free lyric-card game through HTTP and measured legal moves.

No game/client bridge, ads, purchase, draw, task-proof report, or write retry is
used. Each production board is generated once, planned without alteration, and
then actually advanced one legal click/arrival at a time on a monotonic clock.
Only that executed trajectory can produce ClearInfo.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import random
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from modules.qq_tasks import match_card_rules as rules


_ENTRY = "https://game.y.qq.com/tmegames/qm_match_card/index.html"
_ROOT = _ENTRY.rsplit("/", 1)[0] + "/"
_GAME_SERVICE = "match_card.MatchCardApi"
_HEARTBEAT_SERVICE = "behavior_anti_cheat.AntiCheatApi"
_HOME_MODULE = "music.medalCard.MedalCardSrv"
_TASK_MODULE = "music.medalCard.MedalCardTaskSrv"
_DEFAULT_UA = "MultiPlatformToolkit/HTTP-match-card"
_UPGRADE_ASSET = (
    "assets/resources/import/0c/0ceced919.92914.json",
    "bdbd09dad4a175e75fc4e5f1fefa97a2cab30ea6749c8af88b8691ac60d39bb8",
)
_ASSETS = (
    ("src/settings.2c21c.js",
     "258b2a60baa3f5636c40d9abf8299589178d039ad6dbe3f92f78a25ca94acafe"),
    ("main.4929c.js",
     "c2b4434f76cde42ac3377f4b64cbb8d7b9e6bbcd3cc76fae0a6401e5f86808b2"),
    ("assets/main/index.62521.js",
     "c1840f817be43bf6dce58e512b175d0646b6b8f804e68e0e59a76435bc78d6b8"),
    ("cocos2d-js-min.15c89.js",
     "76b1d1d705f23043f9b0ffcaafa9bd2ea220be9c159ed23aca4f932f31bf0978"),
    ("assets/resources/config.da966.json",
     "d8648b968a90d2116e810424195afe3efd15a53ccb1bd541b449d4b147b39dd7"),
    _UPGRADE_ASSET,
)
# The December release changes the bootstrap and resource manifest. Its maps
# and upgrade animation have the same digests as the November release.
_DECEMBER_ASSETS = (
    ("src/settings.966db.js",
     "da089a7cdf73d9deaade8030e1daf2e464565e02f23863f6d20d1acf23510bf0"),
    ("main.20588.js",
     "ca6c2f0a38a32c617754612c2571b166b0b567d0c9604f409feed7866dc35836"),
    ("assets/main/index.dc856.js",
     "7e7823ab967408f20e6a26bcbb85d89ca9b02039813eb982fe29cc16b2d1ebba"),
    ("cocos2d-js-min.c0156.js",
     "d7f611954b5e656c687ff979063e20112d85d02c74c25acb5dcd1e03be7acd39"),
    ("assets/resources/config.a3a0b.json",
     "7675f355b9179a5f311152f42a3c4ae1bd11e97b063e7b5875726f85bc64f289"),
    _UPGRADE_ASSET,
)
_BOOTSTRAP = re.compile(rb"(?<![\w.-])(?:src/settings|main|cocos2d-js-min)\.[\w-]+\.js(?![\w.-])")
_ENTRANCE_SECONDS = rules.ENTRY_SECONDS
_UPGRADE_SECONDS = rules.UPGRADE_ENTER_SECONDS + rules.UPGRADE_DISMISS_SECONDS


class MatchCardGameError(Exception):
    def __init__(self, message, *, changed=False, readback=None):
        super().__init__(message)
        self.changed = changed
        # Only numeric counts/progress, never order IDs, task proof or URLs.
        self.readback = readback or {}


def _integer(value, minimum=0, maximum=9_000_000_000_000_000):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise MatchCardGameError("卡了个卡数字配置未确认，已停止")
    return value


def _text(value, maximum, *, empty=False):
    return (isinstance(value, str) and len(value) <= maximum
            and (empty or bool(value.strip()))
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _pool(value):
    if (not isinstance(value, str)
            or not re.fullmatch(r"[0-9]{1,20}-[0-9]{1,10}", value)
            or any(int(part) <= 0 for part in value.split("-"))):
        raise MatchCardGameError("卡了个卡缺少有效普通歌词卡池")
    return value


def parse_match_card_target(url):
    """Accept only the inspected production lyrics-task URL and one pool."""
    try:
        if not _text(url, 4096):
            raise ValueError
        parsed = urlsplit(url.replace("&amp;", "&"))
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=12)
        if (parsed.scheme != "https" or parsed.hostname != "game.y.qq.com"
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.fragment or len(parsed.query) > 2048
                or parsed.path != "/tmegames/qm_match_card/index.html"
                or set(query) - {"_button", "_hidehd", "_miniplayer", "biz", "cardPoolId"}
                or any(len(v) != 1 for v in query.values())
                or query.get("biz") != ["lyrics"]):
            raise ValueError
        for name in ("_button", "_hidehd", "_miniplayer"):
            if name in query and not re.fullmatch(r"[0-9]{1,2}", query[name][0]):
                raise ValueError
        return _pool(query.get("cardPoolId", [""])[0])
    except (TypeError, ValueError):
        raise MatchCardGameError("卡了个卡入口不是已核对的普通歌词卡任务") from None


def _medal_read(client, module, method, param):
    try:
        response = client._medal_call(module, method, param)
        if not isinstance(response, (tuple, list)) or len(response) != 2:
            raise ValueError
        code, data = response
        if type(code) is not int or code != 0 or not isinstance(data, dict):
            raise ValueError
        return data
    except Exception:
        raise MatchCardGameError("卡了个卡HTTP只读状态未确认，未重试") from None


def _home(client, pool):
    data = _medal_read(client, _HOME_MODULE, "GetCardHomepage", {"PoolID": pool})
    vip, status = data.get("SVipPoolInfo"), data.get("StatusInfo")
    if (not isinstance(vip, dict) or vip.get("SVipPool") is not False
            or _integer(vip.get("SinglePrice")) != 0
            or _integer(vip.get("TenPrice")) != 0
            or not isinstance(status, dict) or _integer(status.get("Status")) != 0):
        raise MatchCardGameError("卡池普通免费属性或开放状态未确认，未开始游戏")
    return _integer(data.get("RemainDraws"), maximum=999_999_999_999)


def _tasks(client, pool):
    data = _medal_read(client, _TASK_MODULE, "GetTaskList",
                       {"GroupKeyType": 1, "GroupKey": pool, "From": 1})
    rows = data.get("TaskList")
    if (type(data.get("Svip")) is not bool or not isinstance(rows, list)
            or len(rows) > 200 or any(not isinstance(row, dict) for row in rows)):
        raise MatchCardGameError("歌词卡游戏任务列表未确认，未开始游戏")
    return rows


def _identity(task):
    task_id, unique = task.get("TaskID"), task.get("UniqueID")
    if (type(task_id) is int and 0 < task_id <= 9_223_372_036_854_775_807
            and _text(unique, 512)):
        return task_id, unique
    return None


def _task(rows, pool):
    candidates = []
    for row in rows:
        if type(row.get("TaskType")) is not int or row["TaskType"] != 15:
            continue
        button = row.get("Btn")
        if (not isinstance(button, dict) or button.get("ContentType") != ""
                or button.get("Content") != ""):
            continue
        try:
            target = parse_match_card_target(button.get("Scheme"))
        except MatchCardGameError:
            continue
        if target == pool:
            candidates.append(row)
    if len(candidates) != 1:
        raise MatchCardGameError("未找到唯一匹配普通卡池的真实卡了个卡任务")
    row = candidates[0]
    if (_identity(row) is None or type(row.get("AchievedTimes")) is not int
            or row["AchievedTimes"] != 0 or type(row.get("TotalTimes")) is not int
            or not 0 <= row["TotalTimes"] <= 1):
        raise MatchCardGameError("卡了个卡任务身份或进度未确认，未开始游戏")
    # TotalTimes=0 is the real production task, not unlimited game permission.
    # Only GetStartPage.LeftPlayTimes authorizes the single game below.
    return row


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MatchCardHTTP:
    def __init__(self, client):
        self.cookie, self.uin = getattr(client, "cookie", None), str(getattr(client, "uin", ""))
        if (not _text(self.cookie, 65_536) or not re.fullmatch(r"[0-9]{1,20}", self.uin)
                or int(self.uin) <= 0):
            raise MatchCardGameError("卡了个卡缺少有效的已有登录态")
        agent = getattr(client, "user_agent", _DEFAULT_UA)
        self.user_agent = agent if _text(agent, 1024) else _DEFAULT_UA

    def request(self, method, data):
        reads = {"GetStartPage", "GetRewardInfo"}
        if method not in reads | {"GenerateOrderID", "StartGame", "SettleGame", "ReportHeartbeat"}:
            raise MatchCardGameError("卡了个卡接口尚未核对")
        service = _HEARTBEAT_SERVICE if method == "ReportHeartbeat" else _GAME_SERVICE
        changed = method not in reads
        headers = {"Cookie": self.cookie, "User-Agent": self.user_agent,
                   "Origin": "https://game.y.qq.com", "Referer": _ENTRY,
                   "Content-Type": "application/json", "X-Auth-App-ID": "201915",
                   "X-Auth-Ticket": self.cookie, "X-Auth-Uid": self.uin,
                   "x-gopen-app-id": "30000057", "devopsid": "0"}
        try:
            body = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf-8")
            req = urllib.request.Request("https://mapi.y.qq.com/" + service + "/" + method,
                                         data=body, headers=headers)
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=15) as response:
                if (response.status != 200 or any(response.headers.get(key) not in (None, "", "0")
                        for key in ("x-error-code", "grpc-status"))):
                    raise ValueError
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError
                result = json.loads(raw)
            if (not isinstance(result, dict) or result.get("verifyUrl")
                    or any(key in result and (type(result[key]) not in (str, int)
                               or result[key] not in (0, "0"))
                           for key in ("code", "error_code", "errCode"))):
                raise ValueError
            return result
        except Exception:
            raise MatchCardGameError("卡了个卡HTTP响应未确认，已停止且未重试",
                                     changed=changed) from None


def _start_page(http, pool):
    data = http.request("GetStartPage", {"CardPoolID": pool})
    return {"remaining": _integer(data.get("LeftPlayTimes", 0), maximum=10),
            "rule_id": _integer(data.get("RuleID", 0), maximum=2_147_483_647)}


def _reward_options(http, pool):
    data = http.request("GetRewardInfo", {"CardPoolID": pool})
    rows = data.get("RewardList")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise MatchCardGameError("卡了个卡免费奖励配置未确认，未开始游戏")
    options = set()
    for row in rows:
        if not isinstance(row, dict) or not _text(row.get("RewardName", ""), 256, empty=True):
            raise MatchCardGameError("卡了个卡免费奖励配置未确认，未开始游戏")
        options.add((row.get("RewardName", ""), _integer(row.get("RewardNum"), 1, 1_000_000)))
    return options


def _public_bytes(url, maximum=2_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": _DEFAULT_UA})
    with urllib.request.build_opener(_NoRedirect()).open(req, timeout=25) as response:
        if response.status != 200:
            raise ValueError
        raw = response.read(maximum + 1)
        if len(raw) > maximum:
            raise ValueError
        return raw


def _release_assets(entry):
    """Only allow a complete known release. Never use a URL from the HTML."""
    scripts = set(_BOOTSTRAP.findall(entry))
    for release in (_DECEMBER_ASSETS, _ASSETS):
        expected = {name.encode() for name, _ in release if not name.startswith("assets/")}
        if len(expected) == 3 and scripts == expected:
            return release
    raise MatchCardGameError("卡了个卡官方入口版本已变化或不完整，未开局")


def _read_asset(name):
    """A single retry is safe only for transient public GET errors, before ordering."""
    for attempt in range(2):
        try:
            if name:
                return _public_bytes(_ROOT + name)
            return _public_bytes(_ENTRY, 200_000)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in (502, 503, 504):
                break
        except (TimeoutError, ConnectionError, http.client.IncompleteRead, urllib.error.URLError):
            pass
        except (OSError, ValueError, http.client.HTTPException):
            break
        if not attempt:
            time.sleep(0.5)
    raise MatchCardGameError(f"卡了个卡官方资源读取失败（{name or '入口页'}），未开局") from None


def _verify_assets():
    """Pin the active bootstrap, rules, engine, popup animation and both maps."""
    for name, digest in _release_assets(_read_asset("")):
        if hashlib.sha256(_read_asset(name)).hexdigest() != digest:
            raise MatchCardGameError(f"卡了个卡官方资源校验失败（{name}），未开局")
    maps = {}
    for level, (name, _digest) in rules.MAP_ASSETS.items():
        try:
            maps[level] = rules.parse_map_asset(_read_asset(name), level)
        except rules.MatchRulesError:
            raise MatchCardGameError(f"卡了个卡第 {level} 关地图校验失败，未开局") from None
    return maps


def _levels(start):
    if not isinstance(start, dict):
        raise MatchCardGameError("卡了个卡开局配置未确认，不提交结果")
    _integer(start.get("CreatedAt"), 1)
    rows = start.get("LevelInfos")
    if not isinstance(rows, list) or len(rows) != 2:
        raise MatchCardGameError("卡了个卡必须返回两个正式关卡，不提交结果")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise MatchCardGameError("卡了个卡关卡配置未确认，不提交结果")
        level = _integer(row.get("LevelNo"), 1, 2)
        duration = _integer(row.get("DurationSeconds"), 1, 3600)
        cards = row.get("CardList")
        if level in result or not isinstance(cards, list) or not 1 <= len(cards) <= 200:
            raise MatchCardGameError("卡了个卡牌面配置未确认，不提交结果")
        for card in cards:
            if (not isinstance(card, dict) or type(card.get("CardID")) not in (str, int)
                    or not _text(str(card["CardID"]), 256)
                    or not _text(card.get("ThumbnailImgLink"), 8192)):
                raise MatchCardGameError("卡了个卡牌面配置未确认，不提交结果")
        result[level] = {**row, "LevelNo": level, "DurationSeconds": duration}
    return result


class _LevelTimeout(Exception):
    pass


class _MatchSession:
    def __init__(self, http, order, rule_id, *, clock=None, sleep=None, wall_clock=None, rng=None):
        self.http, self.order, self.rule_id = http, order, rule_id
        self.clock, self.sleep = clock or time.monotonic, sleep or time.sleep
        self.wall_clock, self.rng = wall_clock or time.time, rng or random.random
        self.last_now = None
        self.started = self._now()
        self.next_heartbeat, self.heartbeat_interval = self.started, 3.0
        self.heartbeats, self.clicks, self.eliminated, self.peak_slots = 0, 0, 0, 0
        self.playing_started, self.playing_seconds = None, 0.0
        self.level, self.levels_cleared = 0, 0

    def _now(self):
        value = self.clock()
        if (type(value) not in (int, float) or not math.isfinite(value)
                or (self.last_now is not None and value < self.last_now)):
            raise MatchCardGameError("卡了个卡实际计时异常，不提交结果")
        self.last_now = value
        return value

    def _playing(self, active):
        now = self._now()
        if active and self.playing_started is None:
            self.playing_started = now
        elif not active and self.playing_started is not None:
            self.playing_seconds += now - self.playing_started
            self.playing_started = None

    def _tick(self):
        started = self._now()
        if started - self.started > 7_300:
            raise MatchCardGameError("卡了个卡会话超出已核对时长，不提交结果")
        if started < self.next_heartbeat:
            return
        data = self.http.request("ReportHeartbeat", {"RuleId": self.rule_id, "UniqueId": self.order})
        if _integer(data.get("RetCode")) != 0:
            raise MatchCardGameError("卡了个卡真实心跳未确认，不提交结果")
        raw = data.get("NextHeartbeatMs")
        try:
            interval = float(raw) if type(raw) in (str, int, float) else 0
        except (TypeError, ValueError):
            interval = 0
        if math.isfinite(interval) and interval > 0:
            self.heartbeat_interval = interval / 1000
        self.heartbeats += 1
        # Same start-to-start timing as the official response-duration subtraction.
        self.next_heartbeat = max(self._now(), started + self.heartbeat_interval)

    def _check_deadline(self, deadline):
        if deadline is not None and self._now() >= deadline:
            raise _LevelTimeout

    def _wait(self, seconds, deadline=None):
        end = self._now() + seconds
        for _ in range(200_000):
            self._tick()
            self._check_deadline(deadline)
            now = self._now()
            if now >= end:
                return
            duration = min(0.05, end - now)
            if self.next_heartbeat > now:
                duration = min(duration, self.next_heartbeat - now)
            if deadline is not None:
                duration = min(duration, deadline - now)
            if duration > 0:
                self.sleep(duration)
        raise MatchCardGameError("卡了个卡实际时钟未前进，不提交结果")

    def _play_level(self, board, duration):
        self._playing(True)
        deadline = self._now() + duration
        self._wait(_ENTRANCE_SECONDS[self.level], deadline)
        plan = rules.solve(board, max_nodes=100_000, max_seconds=2)
        self._tick()
        self._check_deadline(deadline)
        if plan is None or not rules.replay(board, plan)["cleared"]:
            raise MatchCardGameError("单次真实牌局未找到合法通关方案，未重排或提交结果")
        blockers = rules.blocking_masks(board)
        alive, tray, executed = (1 << len(board)) - 1, {}, []
        for index in plan:
            self._tick()
            self._check_deadline(deadline)
            if (type(index) is not int or not 0 <= index < len(board)
                    or not alive & (1 << index) or blockers[index] & alive
                    or sum(tray.values()) >= 7):
                raise MatchCardGameError("实际点击被遮挡、重复或满槽，不提交结果")
            # The card leaves its board slot on click, reaches the tray only after
            # the complete official 3/24 + 8/24-second flight, then matches.
            alive ^= 1 << index
            self._wait(rules.CLICK_FLIGHT_SECONDS, deadline)
            face = board[index].face
            tray[face] = tray.get(face, 0) + 1
            self.peak_slots = max(self.peak_slots, sum(tray.values()))
            self.clicks += 1
            executed.append(index)
            if tray[face] == 3:
                del tray[face]
                self.eliminated += 3
            if sum(tray.values()) >= 7:
                raise MatchCardGameError("实际卡槽已满，不提交未复现的复活结果")
        facts = rules.replay(board, executed)
        if alive or tray or not facts["cleared"] or len(executed) != len(board):
            raise MatchCardGameError("实际逐张回放未清场，不提交通关结果")
        self._playing(False)
        self.levels_cleared += 1

    def play(self, start, maps):
        levels = _levels(start)
        cleared = False
        try:
            for level in (1, 2):
                self.level = level
                # Exactly one generation per level; never reroll a hard board.
                board = rules.build_board(maps[level], levels[level], biz="lyrics", rng=self.rng)
                # The first entry wait ticks immediately after the level becomes
                # playing; a blocking heartbeat therefore consumes real time.
                self._play_level(board, levels[level]["DurationSeconds"])
                if level == 1:
                    self._wait(_UPGRADE_SECONDS)
            cleared = self.levels_cleared == 2
        except _LevelTimeout:
            self._playing(False)
        self._playing(False)
        elapsed_ms = (self._now() - self.started) * 1000
        pause_ms = max(0, math.floor(elapsed_ms - self.playing_seconds * 1000))
        wall = self.wall_clock()
        if type(wall) not in (int, float) or not math.isfinite(wall) or wall <= 0:
            raise MatchCardGameError("卡了个卡真实结算时间未确认，不提交结果")
        return {"clear_info": {"LevelNo": self.level, "IsClear": cleared,
                               "ClearTime": math.floor(wall * 1000), "PauseTime": pause_ms},
                "clicks": self.clicks, "eliminated": self.eliminated,
                "levels_cleared": self.levels_cleared, "peak_slots": self.peak_slots,
                "elapsed_ms": math.floor(elapsed_ms),
                "playing_ms": math.floor(self.playing_seconds * 1000),
                "heartbeat_count": self.heartbeats}


def _clear_status(value):
    aliases = {"EClearResultSuccess": 1, "Success": 1, "EClearResultFail": 2,
               "Fail": 2, "EClearResultCheckFail": 3, "CheckFail": 3,
               "EClearStatusUnknown": 0, "Unknown": 0}
    if isinstance(value, str) and value.strip() in aliases:
        return aliases[value.strip()]
    return _integer(value, maximum=5)


def _readback(client, http, pool, identity):
    state, errors = {}, []
    try:
        state["remaining"] = _start_page(http, pool)["remaining"]
    except Exception:
        errors.append("剩余次数未确认")
    try:
        state["balance"] = _home(client, pool)
    except Exception:
        errors.append("抽卡余额未确认")
    try:
        matches = [row for row in _tasks(client, pool) if _identity(row) == identity]
        if len(matches) != 1:
            raise ValueError
        state["task_progress"] = _integer(matches[0].get("AchievedTimes"))
    except Exception:
        errors.append("游戏任务进度未确认")
    return state, errors


_BEIJING = timezone(timedelta(hours=8))


def _journal_path(client, pool, directory=None):
    """Per account, pool and Beijing day journal; never stores order IDs."""
    account = str(getattr(client, "uin", ""))
    if not re.fullmatch(r"[0-9]{1,20}", account) or int(account) <= 0:
        raise MatchCardGameError("卡了个卡当前账号身份未确认，未开局")
    fingerprint = hashlib.sha256(account.encode()).hexdigest()[:24]
    day = datetime.now(_BEIJING).strftime("%Y-%m-%d")
    if directory is None:
        from modules.qq_tasks import core
        directory = core.HOME / "match_runs"
    return Path(directory) / f"{day}-{fingerprint}-{pool}.json"


def _load_journal(path):
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"unreadable": True}
    return value if isinstance(value, dict) else {"unreadable": True}


def _write_journal(path, record, *, create=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if create:
        with path.open("x", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)
    else:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)


def _try_write_journal(path, record, *, create=False):
    try:
        _write_journal(path, record, create=create)
        return True
    except OSError:
        return False


def play_free_match_card_game(client, pool_id, *, journal_dir=None):
    """Run at most one existing free lyrics task; never draw or retry writes."""
    pool = _pool(pool_id)
    before_balance = _home(client, pool)
    task = _task(_tasks(client, pool), pool)
    identity = _identity(task)
    http = MatchCardHTTP(client)
    before = _start_page(http, pool)
    if before["remaining"] == 0:
        return {"ok": True, "verified": True, "already": True, "played": 0,
                "remaining": 0, "earned": 0, "balance_before": before_balance,
                "balance_after": before_balance, "msg": "卡了个卡今日已通关或无免费次数（HTTP确认）"}
    if before["rule_id"] <= 0:
        raise MatchCardGameError("卡了个卡首页未返回有效真实心跳规则，未开局")
    journal = _journal_path(client, pool, journal_dir)
    previous = _load_journal(journal)
    attempts = 1
    if previous is not None:
        if previous.get("unreadable"):
            raise MatchCardGameError("卡了个卡执行记录无法读取，未重复开局")
        if previous.get("verified") is True:
            # A verified day is never replayed, including a real-timeout fail.
            if previous.get("state") == "verified":
                return {"ok": True, "verified": True, "already": True, "played": 0,
                        "remaining": before["remaining"], "earned": 0,
                        "balance_before": before_balance, "balance_after": before_balance,
                        "msg": "卡了个卡今日免费局已核实，未重复开局"}
            return {"ok": False, "verified": True, "already": True, "played": 0,
                    "cleared": False, "remaining": before["remaining"], "earned": 0,
                    "balance_before": before_balance, "balance_after": before_balance,
                    "msg": "卡了个卡今日真实超时记录已核验，未再次挑战"}
        # An unconfirmed earlier attempt is reconciled read-only first. Only when
        # the free chance, draw balance and task progress are all exactly equal to
        # the pre-attempt snapshot may one continuation attempt be made.
        after, read_errors = _readback(client, http, pool, identity)
        attempts = previous.get("attempts") if type(previous.get("attempts")) is int else 1
        unchanged = (not read_errors
                     and previous.get("remaining_before") == before["remaining"] == after.get("remaining")
                     and previous.get("balance_before") == before_balance == after.get("balance")
                     and after.get("task_progress") == 0)
        if not unchanged or attempts >= 2:
            _try_write_journal(journal, {**previous, "state": "pending_verification",
                                          "verified": False, "readback": after})
            raise MatchCardGameError("卡了个卡上次执行结果尚未确认，未重复开局",
                                     changed=True, readback=after)
        attempts += 1
    options = _reward_options(http, pool)
    maps = _verify_assets()
    record = {"remaining_before": before["remaining"], "balance_before": before_balance,
              "attempts": attempts, "verified": False}
    try:
        _write_journal(journal, {**record, "state": "start_attempted"}, create=previous is None)
    except OSError:
        raise MatchCardGameError("卡了个卡执行记录未能保存，未开局") from None
    # This call may have succeeded even if its response is lost: never retry it.
    readback = None
    try:
        order = http.request("GenerateOrderID", {}).get("OrderID")
        if not _text(order, 1024):
            raise MatchCardGameError("卡了个卡开局凭证未确认，未重新生成订单")
        order = order.strip()
        start = http.request("StartGame", {"OrderID": order, "CardPoolID": pool})
        _try_write_journal(journal, {**record, "state": "playing"})
        result = _MatchSession(http, order, before["rule_id"]).play(start, maps)
        settled, settle_error = None, False
        try:
            settled = http.request("SettleGame", {"OrderID": order, "ClearInfo": result["clear_info"]})
        except Exception:
            settle_error = True
        # Even an uncertain settlement gets independent, read-only inspection.
        after, read_errors = _readback(client, http, pool, _identity(task))
        readback = after
        if settle_error or read_errors:
            raise MatchCardGameError("卡了个卡本局结算或到账未确认，已回读且未重试", readback=after)
        status = _clear_status(settled.get("ClearStatus"))
        if not result["clear_info"]["IsClear"]:
            if (status != 2 or after["balance"] != before_balance
                    or after["remaining"] != before["remaining"]):
                raise MatchCardGameError("卡了个卡真实超时结果与服务端状态未一致，未确认完成", readback=after)
            _try_write_journal(journal, {**record, "state": "failed", "verified": True,
                                         "earned": 0, "remaining_after": after["remaining"]})
            return {"ok": False, "verified": True, "already": False, "played": 1,
                    "cleared": False, "earned": 0, "remaining": after["remaining"],
                    "balance_before": before_balance, "balance_after": after["balance"],
                    "task_progress_after": after["task_progress"],
                    **{k: v for k, v in result.items() if k != "clear_info"},
                    "msg": "卡了个卡按真实时限结束，本局未通关，未再次挑战"}
        info = settled.get("SettleInfo")
        reward = info.get("RewardInfo") if isinstance(info, dict) else None
        if status != 1 or not isinstance(reward, dict):
            raise MatchCardGameError("卡了个卡服务端未确认本局通关奖励，未重试结算", readback=after)
        earned = _integer(reward.get("RewardNum"), 1, 1_000_000)
        if ((reward.get("RewardName", ""), earned) not in options
                or after["remaining"] != before["remaining"] - 1
                or after["balance"] != before_balance + earned):
            raise MatchCardGameError("卡了个卡已结算，但免费次数或抽卡到账增量尚未确认", readback=after)
        _try_write_journal(journal, {**record, "state": "verified", "verified": True,
                                     "earned": earned, "remaining_after": after["remaining"],
                                     "balance_after": after["balance"]})
        return {"ok": True, "verified": True, "already": False, "played": 1,
                "cleared": True, "earned": earned, "remaining": after["remaining"],
                "balance_before": before_balance, "balance_after": after["balance"],
                "task_progress_after": after["task_progress"],
                **{k: v for k, v in result.items() if k != "clear_info"},
                "msg": f"HTTP卡了个卡两关真实通关，已回读确认抽卡机会增加{earned}次"}
    except MatchCardGameError as exc:
        if readback is None:
            readback, _errors = _readback(client, http, pool, _identity(task))
        _try_write_journal(journal, {**record, "state": "pending_verification",
                                     "verified": False, "readback": readback})
        exc.changed = True
        exc.readback = readback
        raise
    except Exception:
        if readback is None:
            readback, _errors = _readback(client, http, pool, _identity(task))
        _try_write_journal(journal, {**record, "state": "pending_verification",
                                     "verified": False, "readback": readback})
        raise MatchCardGameError("卡了个卡本局状态未确认，未重开或重复结算",
                                 changed=True, readback=readback) from None
