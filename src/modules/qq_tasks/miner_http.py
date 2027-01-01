"""QQ Music star miner over HTTP with pinned numerical rules and real timing.

The child process only receives numerical level data. Authentication and game
orders stay here. No browser, music playback, advertisement callbacks, paid
resources, accelerated clocks, invented catches or automatic write retries.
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

from modules.qq_tasks.miner_game import (
    MinerGameError, _POOL, _balance, _marker_path, _task,
)


_ENTRY = "https://game.y.qq.com/tmegames/web_pages/qm_star_miner/index.html"
_BASE = "https://mapi.y.qq.com/starlight_miner.StarlightMinerApi/"
_ASSET = "js/index.web.105681.6683a6d0.js"
_DIGEST = "240f07af3447348f435301cee8d983959a44f43b68bd131fe8311fac55f2f8c9"
_RUNNER = Path(__file__).with_name("miner_runner.js")
_TYPES = {
    "CatchPropTypeCorrectCover": 1, "CatchPropTypeWrongCover": 2,
    "CatchPropTypeHeart": 3, "CatchPropTypeBeat": 4,
    "CatchPropTypeStone": 5, "CatchPropTypeGhost": 6,
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _number(value, minimum=0, maximum=9_000_000_000_000, *, integer=True):
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,8})?", value):
        value = float(value) if "." in value else int(value)
    if (type(value) not in (int, float) or not math.isfinite(value)
            or not minimum <= value <= maximum or (integer and int(value) != value)):
        raise MinerGameError("星光矿工数字规则不完整，未继续操作")
    return int(value) if integer else value


class MinerHTTP:
    def __init__(self, client):
        from modules.qq_tasks.core import QQ_UA
        self.cookie, self.uin = client.cookie, str(client.uin)
        self.user_agent = getattr(client, "user_agent", QQ_UA)

    def request(self, method, data):
        if method not in ("GetStartPage", "GenerateOrderID", "StartGame",
                          "SettleLevel", "StartNextLevel", "SettleGame"):
            raise MinerGameError("星光矿工接口尚未核对，未发送")
        changed = method != "GetStartPage"
        headers = {"Cookie": self.cookie, "User-Agent": self.user_agent,
                   "Origin": "https://game.y.qq.com", "Referer": _ENTRY,
                   "Content-Type": "application/json", "X-Auth-App-ID": "201915",
                   "X-Auth-Ticket": self.cookie, "X-Auth-Uid": self.uin,
                   "x-gopen-app-id": "30000068", "devopsid": "0"}
        try:
            request = urllib.request.Request(_BASE + method,
                data=json.dumps(data, separators=(",", ":")).encode("utf-8"), headers=headers)
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=15) as response:
                if (response.status != 200 or any(response.headers.get(key) not in (None, "", "0")
                        for key in ("x-error-code", "grpc-status"))):
                    raise ValueError
                raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    raise ValueError
                result = json.loads(raw)
            if (not isinstance(result, dict) or result.get("verifyUrl")
                    or any(key in result and (type(result[key]) is bool or result[key] not in (0, "0"))
                           for key in ("code", "error_code", "errCode"))):
                raise ValueError
            return result
        except Exception:
            raise MinerGameError(f"星光矿工 {method} 响应未确认，已停止且未重试", changed=changed) from None


def _state(http, pool):
    data = http.request("GetStartPage", {"ActivityID": pool})
    stamina, roles = data.get("Stamina"), data.get("RoleList")
    if not isinstance(stamina, dict) or not isinstance(roles, list) or not roles:
        raise MinerGameError("星光矿工免费体力或角色未确认，未开局")
    # The official default role has an empty RoleID. It is a valid selection.
    role = roles[0].get("RoleID") if isinstance(roles[0], dict) else None
    if not isinstance(role, str) or len(role) > 128 or any(ord(c) < 32 for c in role):
        raise MinerGameError("星光矿工角色未确认，未开局")
    rules = data.get("RuleInfo", {}).get("RuleDesc", "") if isinstance(data.get("RuleInfo"), dict) else ""
    if (not isinstance(rules, str) or "每局游戏消耗1体力值" not in rules
            or "看广告+1体力值" not in rules or any(word in rules for word in ("购买体力", "付费体力"))):
        raise MinerGameError("星光矿工免费体力来源规则未确认，未开局")
    return {"energy": _number(stamina.get("CurrentStamina", 0), maximum=6), "role": role}


def _cache_asset():
    from modules.qq_tasks import core
    cache = core.HOME / "miner_assets"
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(_ENTRY, timeout=20) as response:
            entry = response.read(200_001)
            if response.status != 200 or len(entry) > 200_000 or _ASSET.encode() not in entry:
                raise ValueError
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / _ASSET.rsplit("/", 1)[-1]
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != _DIGEST:
            with opener.open(_ENTRY.rsplit("/", 1)[0] + "/" + _ASSET, timeout=25) as response:
                raw = response.read(1_000_001)
                if response.status != 200 or len(raw) > 1_000_000 or hashlib.sha256(raw).hexdigest() != _DIGEST:
                    raise ValueError
            temporary = path.with_suffix(".download")
            temporary.write_bytes(raw)
            temporary.replace(path)
        return path
    except Exception:
        raise MinerGameError("星光矿工官方数值规则版本校验失败，未开局") from None


def _prepare_runner():
    node = shutil.which("node")
    if not node:
        raise MinerGameError("星光矿工需要 Node.js 计算数值规则，当前未安装，未开局")
    command = [node, str(_RUNNER), str(_cache_asset())]
    try:
        probe = subprocess.run([*command, "--probe"], capture_output=True, text=True,
            encoding="utf-8", timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads(probe.stdout)
        if (probe.returncode or result != {"ok": True, "score": 100, "catches": 1, "collision": True}):
            raise ValueError
    except Exception:
        raise MinerGameError("星光矿工数值规则预检失败，未开局") from None
    return command


def _level(response, *, expected=1, previous_score=None):
    raw = response.get("LevelInfo")
    if not isinstance(raw, dict) or not isinstance(raw.get("PropList"), list):
        raise MinerGameError("星光矿工关卡规则不完整，不提交结果")
    level = {"LevelNo": _number(raw.get("LevelNo", 0), minimum=1, maximum=10),
             "DurationSeconds": _number(raw.get("DurationSeconds") or 45, minimum=1, maximum=300),
             "TargetScore": _number(raw.get("TargetScore", 0), maximum=1_000_000),
             "CurrentScore": _number(raw.get("CurrentScore", 0) if previous_score is None else previous_score,
                                     minimum=-1_000_000, maximum=1_000_000), "PropList": []}
    if level["LevelNo"] != expected or not 1 <= len(raw["PropList"]) <= 32:
        raise MinerGameError("星光矿工关卡顺序或道具数量未覆盖，不提交结果")
    static_count = moving_count = 0
    for prop in raw["PropList"]:
        if not isinstance(prop, dict):
            raise MinerGameError("星光矿工道具规则不完整，不提交结果")
        raw_kind = prop.get("PropType", 0)
        kind = _number(_TYPES.get(raw_kind, raw_kind) if isinstance(raw_kind, str) else raw_kind, minimum=1, maximum=6)
        fallback_score = {1: 100, 2: 0, 3: 150, 4: 250, 5: 30, 6: -250}[kind]
        clean = {"PropType": kind,
                 "Score": _number(prop.get("Score", fallback_score), minimum=-100_000, maximum=100_000),
                 "HookRecoverSpeed": _number(prop.get("HookRecoverSpeed", 0), maximum=100_000, integer=False)}
        extra = prop.get("Extra")
        # Protobuf emits null for props without a oneof extension. The official
        # catch reducer treats it like an omitted extension.
        if extra is None:
            extra = {}
        if not isinstance(extra, dict):
            raise MinerGameError("星光矿工道具扩展规则异常，不提交结果")
        cover = extra.get("CorrectCover")
        if cover is not None:
            if not isinstance(cover, dict):
                raise MinerGameError("星光矿工卡片标识异常，不提交结果")
            clean["Extra"] = {"CorrectCover": {"AlbumID": _number(cover.get("AlbumID", 0))}}
        static_count += kind not in (4, 6)
        moving_count += kind in (4, 6)
        level["PropList"].append(clean)
    if static_count > 24 or moving_count > 8:
        raise MinerGameError("星光矿工道具布局超出官方数值范围，不提交结果")
    return level


class _Runner:
    def __init__(self, command):
        self.output = queue.Queue()
        try:
            self.process = subprocess.Popen([*command, "--play"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            def read():
                try:
                    while line := self.process.stdout.readline(250_001):
                        if len(line) > 250_000:
                            break
                        self.output.put(line)
                finally:
                    self.output.put(None)
            threading.Thread(target=read, daemon=True).start()
            if self.receive(10) != {"ready": True}:
                raise ValueError
        except Exception:
            self.close()
            raise MinerGameError("星光矿工数值进程未就绪，未开局") from None

    def receive(self, timeout):
        try:
            line = self.output.get(timeout=timeout)
            result = json.loads(line) if line is not None else None
            if not isinstance(result, dict) or result.get("error"):
                raise ValueError
            return result
        except Exception:
            raise MinerGameError("星光矿工数值计算中断或超时，未重复提交") from None

    def play(self, level, reset_key):
        try:
            self.process.stdin.write(json.dumps({"level": level, "reset_key": reset_key}) + "\n")
            self.process.stdin.flush()
        except Exception:
            raise MinerGameError("星光矿工数值进程中断，未重复提交") from None
        return self.receive(level["DurationSeconds"] + 10)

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


def _prop_key(prop):
    return (prop["PropType"], json.dumps(prop.get("Extra", {}), sort_keys=True))


def _validate_trace(result, level, began_ms, ended_ms, elapsed):
    request = result.get("settlement")
    if not isinstance(request, dict) or set(request) != {"LevelNo", "ActionTimeline", "SettleAttempt", "LevelStartAt", "LevelEndAt"}:
        raise MinerGameError("星光矿工真实过程字段不完整，未提交结算")
    start, end = request["LevelStartAt"], request["LevelEndAt"]
    _number(start, minimum=began_ms, maximum=ended_ms)
    _number(end, minimum=start, maximum=ended_ms)
    if (request["LevelNo"] != level["LevelNo"] or type(request["SettleAttempt"]) is not int
            or request["SettleAttempt"] != 0 or end-start > elapsed*1000+100
            or not isinstance(request["ActionTimeline"], list)
            or len(request["ActionTimeline"]) > len(level["PropList"])):
        raise MinerGameError("星光矿工关卡或真实计时不一致，未提交结算")
    available = {}
    for prop in level["PropList"]:
        available.setdefault(_prop_key(prop), []).append(prop["Score"])
    score, previous = level["CurrentScore"], start
    for action in request["ActionTimeline"]:
        try:
            if set(action) != {"ActionAt", "ActionType", "Extra"} or action["ActionType"] != 1:
                raise ValueError
            at = _number(action["ActionAt"], minimum=previous+780, maximum=end)
            catch = action["Extra"]["CatchPropAction"]
            if set(action["Extra"]) != {"CatchPropAction"} or set(catch) != {"PropType", "Extra"}:
                raise ValueError
            key = _prop_key(catch)
            scores = available[key]
            # Identical action identities must have identical scoring rules.
            if not scores or len(set(scores)) != 1:
                raise ValueError
            score += scores.pop()
            previous = at
        except (ValueError, TypeError, KeyError):
            raise MinerGameError("星光矿工抓取过程与服务器道具不一致，未提交结算") from None
    count = len(request["ActionTimeline"])
    all_caught = count == len(level["PropList"])
    if (result.get("caught") != count or result.get("score") != score
            or result.get("all_caught") is not all_caught
            or (not all_caught and end-start < level["DurationSeconds"]*1000)
            or _number(result.get("elapsed_ms"), maximum=int(elapsed*1000)+100) < end-start-100):
        raise MinerGameError("星光矿工实际分数或结束条件不一致，未提交结算")
    return request, score


def _reward_name(name):
    """Official lyric-card draw rewards: 抽卡机会 / 抽卡次数, optionally card-prefixed."""
    return "抽卡" in name and ("机会" in name or "次数" in name)


def _boolean(value):
    if value in (None, False, 0, "0"):
        return False
    if value in (True, 1, "1"):
        return True
    raise MinerGameError("星光矿工通关状态异常，未继续游戏")


def _play_order(http, runner, pool, state):
    order = http.request("GenerateOrderID", {}).get("OrderID")
    if type(order) is int and order > 0:
        order = str(order)
    if not isinstance(order, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", order):
        raise MinerGameError("星光矿工订单未确认，未继续开局")
    response = http.request("StartGame", {"OrderID": order, "SingerID": 0,
                                        "RoleID": state["role"], "ActivityID": pool})
    level = _level(response)
    scores, catches, total_ms = [], 0, 0
    for reset in range(1, 11):
        began_ms, began = int(time.time()*1000), time.monotonic()
        result = runner.play(level, reset)
        elapsed, ended_ms = time.monotonic()-began, int(time.time()*1000)
        request, score = _validate_trace(result, level, began_ms, ended_ms, elapsed)
        settlement = http.request("SettleLevel", {"OrderID": order, **request}).get("SettleInfo")
        if (not isinstance(settlement, dict)
                or _number(settlement.get("LevelNo", 0)) != level["LevelNo"]
                or _number(settlement.get("CurrentScore", 0), minimum=-1_000_000, maximum=1_000_000) != score):
            raise MinerGameError("星光矿工逐关结算与实际过程不一致，未重试")
        scores.append(score)
        catches += result["caught"]
        total_ms += result["elapsed_ms"]
        cleared, passed = _boolean(settlement.get("IsCleared")), _boolean(settlement.get("IsPassed"))
        if cleared or not passed:
            break
        if reset >= 10:
            raise MinerGameError("星光矿工后续关卡超出已核对范围，未继续")
        level = _level(http.request("StartNextLevel", {"OrderID": order, "LevelNo": level["LevelNo"]}),
                       expected=level["LevelNo"]+1, previous_score=score)
    final = http.request("SettleGame", {"OrderID": order}).get("SettleInfo")
    if not isinstance(final, dict):
        raise MinerGameError("星光矿工最终结算尚未确认，未重复提交")
    reward = final.get("RewardInfo")
    if reward is None:
        reward = {}
    if not isinstance(reward, dict):
        raise MinerGameError("星光矿工抽卡奖励格式未确认，未重复提交")
    raw_num = reward.get("RewardNum")
    earned = 0 if raw_num is None else _number(raw_num, maximum=3)
    # The official page reads SettleInfo.FinalScore optionally (falsy means it
    # falls back to the local score). Per-level CurrentScore was already
    # confirmed by SettleLevel, so only compare FinalScore when it is present.
    final_score = final.get("FinalScore")
    if final_score is not None:
        final_score = _number(final_score, minimum=-1_000_000, maximum=1_000_000)
    name = reward.get("RewardName")
    name = name.strip() if isinstance(name, str) else ""
    name_ok = bool(name) and len(name) <= 32 and all(c.isprintable() for c in name) and _reward_name(name)
    diagnosis = {"expected_score": scores[-1], "final_score_present": final_score is not None,
                 "final_score": final_score, "reward_num": earned, "reward_name_ok": name_ok}
    if name:
        diagnosis["reward_name"] = name[:32]
    if (earned and not name_ok) or (final_score is not None and final_score != scores[-1]):
        raise MinerGameError("星光矿工最终分数或抽卡奖励未确认，未重复提交", readback=diagnosis)
    return {"settled": True, "earned": earned, "levels": len(scores),
            "scores": scores, "catches": catches, "duration_ms": total_ms,
            "final_score_present": final_score is not None, "reward_name_ok": name_ok}


def _save(marker, value, *, create=False):
    try:
        if create:
            with marker.open("x", encoding="utf-8") as handle:
                json.dump(value, handle, ensure_ascii=False)
        else:
            from app.file_io import replace_file
            temporary = marker.with_suffix(".tmp")
            temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            replace_file(temporary, marker)
    except OSError:
        raise MinerGameError("星光矿工执行记录未能保存，未继续开局") from None


def play_free_miner_game(client, pool_id, *, journal_dir=None):
    """Use available free stamina, independently verify each game, never replay."""
    from modules.qq_tasks import core
    if not isinstance(pool_id, str) or not _POOL.fullmatch(pool_id):
        raise MinerGameError("星光矿工缺少有效普通卡池，未开局")
    marker = _marker_path(client, pool_id, journal_dir or core.HOME / "miner_runs")
    previous = None
    if marker.exists():
        try:
            previous = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if (not isinstance(previous, dict) or previous.get("verified") is not True
                or previous.get("transport") != "http_v1"):
            confirmed = isinstance(previous, dict) and previous.get("verified") is True
            return {"ok": True, "played": 0, "verified": confirmed, "pending": int(not confirmed),
                    "state": "already_attempted", "msg": "星光矿工今日已有开局记录，未重复开局"}
    marker.parent.mkdir(parents=True, exist_ok=True)
    lock = marker.with_suffix(".lock")
    try:
        with lock.open("x", encoding="utf-8") as handle:
            handle.write("http_v1")
    except FileExistsError:
        return {"ok": True, "played": 0, "verified": False, "pending": 1,
                "state": "locked", "msg": "星光矿工已有执行记录占用，未重复开局"}
    except OSError:
        raise MinerGameError("星光矿工无法保存独占记录，未开局") from None
    runner, changed, rows = None, False, []
    readback = {}
    try:
        # Recheck the marker under the exclusive per-day lock.
        if marker.exists():
            current = json.loads(marker.read_text(encoding="utf-8"))
            if current != previous:
                raise MinerGameError("星光矿工记录已变化，未重复开局")
        _task(client, pool_id)
        http = MinerHTTP(client)
        state, before = _state(http, pool_id), _balance(client, pool_id)
        readback.update(balance_before=before, balance_after=before, energy_before=state["energy"],
                        energy_after=state["energy"], games_confirmed=0, earned_confirmed=0)
        if not state["energy"]:
            return {"ok": True, "played": 0, "verified": True, "state": "no_energy",
                    **readback, "msg": "星光矿工当前免费体力为 0，广告加体力仍待真实流程"}
        runner = _Runner(_prepare_runner())
        first_energy, initial_balance = state["energy"], before
        for _ in range(first_energy):
            if _marker_path(client, pool_id, marker.parent) != marker:
                raise MinerGameError("星光矿工执行期间已跨日，未继续开局")
            _save(marker, {"transport": "http_v1", "state": "start_attempted",
                           "verified": False, **readback}, create=not marker.exists())
            changed = True
            row = _play_order(http, runner, pool_id, state)
            # Keep every confirmed numeric snapshot even if a later read fails.
            after = _balance(client, pool_id)
            readback["balance_after"] = after
            next_state = _state(http, pool_id)
            readback["energy_after"] = next_state["energy"]
            row["verified"] = next_state["energy"] == state["energy"]-1 and after == before+row["earned"]
            if not row["verified"]:
                raise MinerGameError("星光矿工已结算，体力或抽卡余额变化不一致，未重复开局")
            rows.append(row)
            readback.update(games_confirmed=len(rows), earned_confirmed=sum(r["earned"] for r in rows))
            _save(marker, {"transport": "http_v1", "state": "verified", "verified": True, **readback})
            state, before = next_state, after
            if not state["energy"]:
                break
        return {"ok": True, "played": len(rows), "changed": True, "verified": True,
                "settled": True, "earned": sum(r["earned"] for r in rows), "games": rows,
                **readback, "balance_before": initial_balance, "energy_before": first_energy,
                "state": "settled",
                "msg": f"星光矿工 HTTP 免费游玩 {len(rows)} 局，已核实获得 {sum(r['earned'] for r in rows)} 次抽卡机会"}
    except Exception as exc:
        # Keep safe numeric settlement diagnostics so an unconfirmed final check
        # can be traced without storing raw responses or reward credentials.
        if isinstance(getattr(exc, "readback", None), dict):
            for key in ("expected_score", "final_score_present", "final_score",
                        "reward_num", "reward_name_ok", "reward_name"):
                if key in exc.readback:
                    readback[key] = exc.readback[key]
        # Read-only recovery, including a lost StartGame/settlement response.
        if changed:
            try:
                readback["balance_after"] = _balance(client, pool_id)
            except Exception:
                pass
            try:
                readback["energy_after"] = _state(http, pool_id)["energy"]
            except Exception:
                pass
        message = str(exc) if isinstance(exc, MinerGameError) else "星光矿工 HTTP 执行中断，未重开或重复结算"
        if changed:
            try:
                _save(marker, {"transport": "http_v1", "state": "pending_verification",
                               "verified": False, **readback})
            except MinerGameError:
                pass
        raise MinerGameError(message, changed=changed, readback=readback) from None
    finally:
        if runner is not None:
            runner.close()
        lock.unlink(missing_ok=True)
