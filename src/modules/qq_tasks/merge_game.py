"""One free QQ Music merge game, using HTTP and official numerical JS rules.

Node runs only the pinned official Box2D/rules modules. Account credentials
stay in this Python process. No browser, music-client API, ads, paid stamina,
accelerated gameplay, invented score, or automatic game-write retries.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit


_BASE = "https://mapi.y.qq.com"
_SERVICE = "/merge_arena.MergeArenaApi/"
_HEARTBEAT = "/behavior_anti_cheat.AntiCheatApi/ReportHeartbeat"
_ENTRY = "https://game.y.qq.com/tmegames/qm_merge_arena/index.html"
_RUNNER = Path(__file__).with_name("merge_runner.js")
_ASSETS = (
    ("cocos2d-js-min.c8011.js", "https://game.y.qq.com/tmegames/qm_merge_arena/cocos2d-js-min.c8011.js",
     "1195fbb17f8a7376cf154a872e8112b77d1aaea78dce8cbbebc18b87e35c955d"),
    ("index.10ae9.js", "https://game.y.qq.com/tmegames/qm_merge_arena/assets/main/index.10ae9.js",
     "ad47ea45dd25723f6d35c91617d95cf2a4a10d79b806847e145a494bda1443d3"),
)


class MergeGameError(Exception):
    def __init__(self, message, *, changed=False):
        super().__init__(message)
        self.changed = changed


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Every API URL is fixed. Never forward account headers or replay a write.
        return None


def parse_merge_target(url: str) -> str:
    try:
        if not isinstance(url, str) or len(url) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in url):
            raise ValueError
        parsed = urlsplit(url.replace("&amp;", "&"))
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=32)
        if (parsed.scheme != "https" or parsed.hostname != "game.y.qq.com"
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.fragment or parsed.path != "/tmegames/qm_merge_arena/index.html"
                or set(query) - {"id", "_hidehd", "_miniplayer", "adtag", "source"}
                or any(len(items) != 1 for items in query.values())):
            raise ValueError
        value = query.get("id", [""])[0]
        if not re.fullmatch(r"[0-9]{1,10}", value) or not 0 < int(value) <= 2_147_483_647:
            raise ValueError
        return value
    except (TypeError, ValueError):
        raise MergeGameError("合成勋章入口缺少有效的官方活动参数") from None


def _number(value, *, minimum=0, maximum=2_147_483_647):
    return (type(value) in (int, float) and math.isfinite(value)
            and minimum <= value <= maximum)


def _integer(value, *, minimum=0, maximum=2_147_483_647):
    return _number(value, minimum=minimum, maximum=maximum) and int(value) == value


def _wire_number(value=0):
    """Host f(): protobuf numbers may be decimal strings; absent scalars are 0."""
    if value is None:
        return 0
    if isinstance(value, str) and re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        value = float(value)
    if not _number(value, minimum=-9_000_000_000_000, maximum=9_000_000_000_000):
        raise MergeGameError("合成勋章数字配置异常，未提交结果")
    return int(value) if int(value) == value else value


class MergeHTTP:
    def __init__(self, client):
        self.cookie, self.uin = client.cookie, str(client.uin)
        from modules.qq_tasks.core import QQ_UA
        self.user_agent = getattr(client, "user_agent", QQ_UA)

    def request(self, method, data):
        if method not in ("GetStartPage", "GenerateOrderID", "StartGame", "SettleGame", "ReportHeartbeat"):
            raise MergeGameError("合成勋章接口尚未核对")
        path = _HEARTBEAT if method == "ReportHeartbeat" else _SERVICE + method
        headers = {"Cookie": self.cookie, "User-Agent": self.user_agent,
                   "Origin": "https://game.y.qq.com", "Referer": _ENTRY,
                   "Content-Type": "application/json", "X-Auth-App-ID": "201915",
                   "X-Auth-Ticket": self.cookie, "X-Auth-Uid": self.uin,
                   "x-gopen-app-id": "30000060", "devopsid": "0"}
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            request = urllib.request.Request(_BASE + path, data=body, headers=headers)
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=12) as response:
                for key in ("x-error-code", "grpc-status"):
                    if response.headers.get(key) not in (None, "", "0"):
                        raise ValueError
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError
                result = json.loads(raw)
            if not isinstance(result, dict) or result.get("verifyUrl"):
                raise ValueError
            for key in ("code", "error_code", "errCode"):
                if key in result and result[key] not in (0, "0"):
                    raise ValueError
            return result
        except Exception:
            # Never expose authenticated request/response details or retry a write.
            raise MergeGameError("合成勋章HTTP响应未确认，已停止且未重试") from None


def _state(http, target):
    result = http.request("GetStartPage", {"ObjectID": target})
    stamina = result.get("Stamina")
    if not isinstance(stamina, dict):
        raise MergeGameError("合成勋章免费体力或心跳规则不完整，未继续游戏")
    current,maximum,rule=(_wire_number(stamina.get("CurrentStamina",0)),
                          _wire_number(stamina.get("MaxStamina",0)),
                          _wire_number(result.get("AntiCheatRuleID",0)))
    if (not _integer(current,maximum=10) or not _integer(maximum,minimum=1,maximum=10)
            or current>maximum or not _integer(rule,minimum=1)):
        raise MergeGameError("合成勋章免费体力或心跳规则不完整，未继续游戏")
    recovery = {"remaining": None, "gain": None, "verified": False}
    try:
        values = [stamina[key] for key in ("AdvertRecoverLeftTimes", "AdvertRecoverStamina")]
        if any(value is None for value in values):
            raise MergeGameError("合成勋章广告恢复额度缺失")
        left, gain = map(_wire_number, values)
        if (_integer(left, maximum=100) and _integer(gain, maximum=10)
                and (left == 0 or gain > 0)):
            recovery = {"remaining": left, "gain": gain, "verified": True}
    except (KeyError, MergeGameError):
        pass
    return {"current":current,"max":maximum,"rule":rule, "ad_recovery": recovery}


def _cache_assets():
    from app.paths import DATA_ROOT
    cache = DATA_ROOT / "qq_tasks" / "merge_assets"
    cache.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, url, digest in _ASSETS:
        path = cache / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            try:
                with urllib.request.urlopen(url, timeout=30) as response:
                    raw = response.read(3_000_001)
                if len(raw) > 3_000_000 or hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError
                temporary = path.with_suffix(".download")
                temporary.write_bytes(raw)
                temporary.replace(path)
            except Exception:
                raise MergeGameError("合成勋章官方规则下载或版本校验失败，未开局") from None
        paths.append(path)
    return paths


def _creation_flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _prepare_runner():
    node = shutil.which("node")
    if not node:
        raise MergeGameError("合成勋章需要Node.js计算官方游戏规则，当前未安装，未开局")
    paths = _cache_assets()
    command = [node, str(_RUNNER), *(str(path) for path in paths)]
    try:
        probe = subprocess.run([*command, "--probe"], capture_output=True, text=True,
                               encoding="utf-8", timeout=20, creationflags=_creation_flags())
        result = json.loads(probe.stdout)
        if (probe.returncode or result.get("ok") is not True
                or result.get("top_medal_removed") is not True
                or result.get("physical_merges", 0) < 1):
            raise ValueError
    except Exception:
        raise MergeGameError("合成勋章官方物理规则预检失败，未开局") from None
    return command


def _validate_start(result):
    levels, conf = result.get("LevelInfos"), result.get("GameConf", {})
    created = _wire_number(result.get("CreatedAt",0))
    if (not _integer(created, minimum=1_000_000_000_000, maximum=9_000_000_000_000)
            or abs(created - time.time() * 1000) > 120_000
            or not isinstance(levels, list) or not 1 <= len(levels) <= 10
            or not isinstance(conf, dict)):
        raise MergeGameError("合成勋章开局配置或时间异常，未提交结果")
    clean_levels = []
    seen = set()
    total_seconds = 0
    for level in levels:
        if not isinstance(level, dict):
            raise MergeGameError("合成勋章关卡配置不完整，未提交结果")
        rules, award = level.get("MergeItemRules"), level.get("Award",{})
        level={**level, **{key:_wire_number(level.get(key,0)) for key in ("LevelNo","TargetScore","DurationSeconds")}}
        if isinstance(award,dict):
            award={"AwardNum":_wire_number(award.get("AwardNum",0)),
                   "AwardName":str(award.get("AwardName") or "")}
        if (not _integer(level.get("LevelNo"), minimum=1, maximum=100)
                or level["LevelNo"] in seen
                or not _integer(level.get("TargetScore"), minimum=1, maximum=1_000_000)
                or not _number(level.get("DurationSeconds"), minimum=1, maximum=300)
                or not isinstance(rules, list) or not 1 <= len(rules) <= 8
                or not isinstance(award, dict) or not _integer(award.get("AwardNum"))
                or not isinstance(award.get("AwardName"), str)):
            raise MergeGameError("合成勋章关卡目标不完整，未提交结果")
        seen.add(level["LevelNo"])
        rule_levels, total_weight = set(), 0
        rules=[{**rule, **{key:_wire_number(rule.get(key,0)) for key in ("Level","DropPercent","MergeScore")}}
               if isinstance(rule,dict) else rule for rule in rules]
        zero_based = any(isinstance(rule, dict) and rule.get("Level") == 0 for rule in rules)
        for rule in rules:
            if (not isinstance(rule, dict)
                    or not _integer(rule.get("Level"), minimum=0 if zero_based else 1, maximum=7 if zero_based else 8)
                    or rule["Level"] in rule_levels
                    or not _number(rule.get("DropPercent"), maximum=1_000_000)
                    or not _integer(rule.get("MergeScore"), maximum=1_000_000)):
                raise MergeGameError("合成勋章掉落或计分规则异常，未提交结果")
            rule_levels.add(rule["Level"])
            total_weight += rule["DropPercent"]
        if total_weight <= 0:
            raise MergeGameError("合成勋章没有有效掉落规则，未提交结果")
        clean_levels.append({**{key: level[key] for key in ("LevelNo", "TargetScore", "DurationSeconds")},
                             "MergeItemRules": [{key: rule[key] for key in ("Level", "DropPercent", "MergeScore")} for rule in rules],
                             "Award": {key: award[key] for key in ("AwardNum", "AwardName")}})
        total_seconds += level["DurationSeconds"]
    revive, info = conf.get("ReviveConf",{}), conf.get("ObjectInfo",{})
    if isinstance(revive,dict):
        revive={key:_wire_number(revive.get(key,0)) for key in ("MaxTimes","AddSeconds","ClearTopPercent")}
    if isinstance(info,dict):
        info={key:str(info.get(key) or "") for key in ("Name","SupportColor")}
    multiplier=_wire_number(conf.get("RewardMultiplier",0))
    if (total_seconds > 900 or not isinstance(revive, dict) or not isinstance(info, dict)
            or not _integer(revive.get("MaxTimes"), maximum=10)
            or not _number(revive.get("AddSeconds"), maximum=300)
            or not _number(revive.get("ClearTopPercent"), maximum=100)
            or not isinstance(info.get("Name"), str) or not isinstance(info.get("SupportColor"), str)
            or not _number(multiplier, maximum=100)):
        raise MergeGameError("合成勋章游戏配置不完整，未提交结果")
    # Only numerical rules and public display labels cross into Node.
    return {"CreatedAt": created, "LevelInfos": clean_levels,
            "GameConf": {"ReviveConf": {key: revive[key] for key in ("MaxTimes", "AddSeconds", "ClearTopPercent")},
                         "ObjectInfo": {key: info[key] for key in ("Name", "SupportColor")},
                         "RewardMultiplier": multiplier}}


class _Runner:
    def __init__(self, command):
        self.output = queue.Queue()
        try:
            self.process = subprocess.Popen([*command, "--play"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                creationflags=_creation_flags())
            def read():
                try:
                    for line in self.process.stdout:
                        if len(line) > 200_000:
                            break
                        self.output.put(line)
                finally:
                    self.output.put(None)
            threading.Thread(target=read, daemon=True).start()
            if self.receive(10) != {"ready": True}:
                raise ValueError
        except Exception:
            self.close()
            raise MergeGameError("合成勋章规则计算进程未就绪，未开局") from None

    def receive(self, timeout):
        try:
            line = self.output.get(timeout=timeout)
        except queue.Empty:
            return None
        if line is None:
            raise MergeGameError("合成勋章规则计算中断，未提交结果")
        try:
            value = json.loads(line)
            if not isinstance(value, dict) or value.get("error"):
                raise ValueError
            return value
        except (ValueError, TypeError):
            raise MergeGameError("合成勋章规则结果未确认，未提交结果") from None

    def send(self, rules):
        try:
            self.process.stdin.write(json.dumps(rules, separators=(",", ":")) + "\n")
            self.process.stdin.flush()
        except Exception:
            raise MergeGameError("合成勋章规则进程中断，未提交结果") from None

    def close(self):
        process = getattr(self, "process", None)
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()


def _heartbeat(http, rule, order):
    result = http.request("ReportHeartbeat", {"RuleId": rule, "UniqueId": order})
    raw_ret = result.get("RetCode")
    try:
        ret = _wire_number(raw_ret) if raw_ret is not None else None
    except MergeGameError:
        ret = None
    if ret != 0:
        raise MergeGameError("合成勋章心跳未通过，已停止且未提交结果")
    interval = result.get("NextHeartbeatMs")
    try:
        value = _wire_number(interval) if interval is not None else None
    except MergeGameError:
        value = None
    return value / 1000 if _number(value, minimum=1, maximum=60_000) else 3.0


def _play(http, runner, rules, state, order):
    began = time.monotonic()
    # The official controller begins the heartbeat immediately after StartGame.
    # Its heartbeat errors are only logged; gameplay and settlement continue.
    try:
        interval = _heartbeat(http, state["rule"], order)
    except MergeGameError:
        interval = 3.0
    next_heartbeat = began + interval
    runner.send(rules)
    deadline = began + sum(level["DurationSeconds"] for level in rules["LevelInfos"]) + 35
    while time.monotonic() < deadline:
        result = runner.receive(max(0.001, min(0.5, next_heartbeat - time.monotonic())))
        if result is not None:
            return result, time.monotonic() - began
        if time.monotonic() >= next_heartbeat:
            sent_at = time.monotonic()
            try:
                interval = _heartbeat(http, state["rule"], order)
            except MergeGameError:
                interval = 3.0
            next_heartbeat = sent_at + interval
    raise MergeGameError("合成勋章游戏运行超时，未提交结果")


def _validate_result(result, rules, elapsed):
    rows = result.get("results")
    if (not isinstance(rows, list) or not 1 <= len(rows) <= len(rules["LevelInfos"])
            or not _integer(result.get("drops"), minimum=1, maximum=10000)
            or not _integer(result.get("merges"), maximum=10000)
            or not _integer(result.get("elapsed_ms"), maximum=int(elapsed * 1000) + 100)):
        raise MergeGameError("合成勋章实际动作结果不完整，未提交结算")
    converted, passed = [], 0
    previous_end = rules["CreatedAt"]
    for index, row in enumerate(rows):
        level = rules["LevelInfos"][index]
        if (not isinstance(row, dict) or row.get("levelNo") != level["LevelNo"]
                or not _integer(row.get("score"), maximum=100_000_000)
                or row.get("endReason") not in (1, 2, 3)
                or not _integer(row.get("startedAt"), minimum=previous_end, maximum=9_000_000_000_000)
                or not _integer(row.get("endedAt"), minimum=row["startedAt"], maximum=9_000_000_000_000)
                or row.get("totalPausedDuration") != 0
                or row["endedAt"] - rules["CreatedAt"] > elapsed * 1000 + 200
                or ((row["endReason"] == 1) != (row["score"] >= level["TargetScore"]))
                or (row["endReason"] != 1 and index != len(rows)-1)):
            raise MergeGameError("合成勋章真实计分或时间不一致，未提交结算")
        passed += row["endReason"] == 1
        previous_end = row["endedAt"]
        converted.append({"LevelNo": row["levelNo"], "Score": row["score"],
                          "EndReason": row["endReason"], "StartedAt": int(row["startedAt"]),
                          "EndedAt": int(row["endedAt"]), "TotalPausedDuration": 0})
    if result.get("passed_count") != passed:
        raise MergeGameError("合成勋章通过关卡数不一致，未提交结算")
    return converted, passed


def play_free_merge_game(client, object_id: str) -> dict:
    if not isinstance(object_id, str) or not re.fullmatch(r"[0-9]{1,10}", object_id) or not 0 < int(object_id) <= 2_147_483_647:
        raise MergeGameError("合成勋章活动参数无效")
    http = MergeHTTP(client)
    before = _state(http, object_id)
    if before["current"] == 0:
        recovery = before["ad_recovery"]
        message = "合成勋章当前免费体力为 0"
        if recovery["verified"] and recovery["remaining"]:
            message += (f"，另有 {recovery['remaining']} 次免费广告恢复，每次 {recovery['gain']} 点体力"
                        "，真实广告流程尚未接通")
        elif recovery["verified"]:
            message += "，当前广告恢复次数也为 0"
        else:
            message += "，广告恢复额度尚未确认"
        return {"played": 0, "changed": False, "settled": False, "confirmed": False,
                "stamina_before": 0, "ad_recovery": recovery, "message": message}
    runner = _Runner(_prepare_runner())
    changed = False
    try:
        # GenerateOrderID alone does not consume stamina; never retry either write.
        changed = True
        order = http.request("GenerateOrderID", {}).get("OrderID")
        if type(order) is int and order > 0:
            order = str(order)
        if not isinstance(order, str) or not 1 <= len(order) <= 256 or any(ord(c) < 33 for c in order):
            raise MergeGameError("合成勋章订单未确认，未继续开局")
        start_request_at = time.monotonic()
        raw = http.request("StartGame", {"OrderID": order, "ObjectID": object_id})
        rules = _validate_start(raw)
        actual, elapsed = _play(http, runner, rules, before, order)
        results, passed = _validate_result(actual, rules, elapsed)
        request_elapsed_ms = int((time.monotonic() - start_request_at) * 1000)
        settled, award = False, 0
        if passed:
            result = http.request("SettleGame", {"OrderID": order, "LevelResults": results})
            reward = result.get("Award")
            reward_num = _wire_number(reward.get("AwardNum",0)) if isinstance(reward,dict) else None
            if (_wire_number(result.get("PassedLevelCount",0)) != passed
                    or _wire_number(result.get("TotalLevel",0)) != len(rules["LevelInfos"])
                    or not isinstance(reward, dict) or not _integer(reward_num)):
                raise MergeGameError("合成勋章结算已提交但未确认，未重复提交")
            settled, award = True, reward_num
        after = _state(http, object_id)
        stamina_confirmed = after["max"] == before["max"] and after["current"] == before["current"]-1
        return {"played": 1, "changed": True, "passed_levels": passed,
                "levels": len(rules["LevelInfos"]), "scores": [row["Score"] for row in results],
                "drops": actual["drops"], "merges": actual["merges"],
                "duration_ms": actual["elapsed_ms"], "request_duration_ms": request_elapsed_ms,
                "settled": settled, "award": award,
                "stamina_before": before["current"], "stamina_after": after["current"],
                "stamina_confirmed": stamina_confirmed, "confirmed": settled and stamina_confirmed,
                "message": f"合成勋章实际游玩完成，通过{passed}关；勋章任务以回读为准"}
    except MergeGameError as exc:
        raise MergeGameError(str(exc), changed=changed or exc.changed) from None
    except Exception:
        raise MergeGameError("合成勋章执行中断，未重开或重复结算", changed=changed) from None
    finally:
        runner.close()
