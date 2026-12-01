"""One free tower game through HTTP and measured, pinned local rules.

The conservative input policy releases each block after 80 ms of real swing
frames. Alternating official initial phases normally exhaust the hearts below
floor 4. Floor/score are always derived from the resulting trajectory. If the
game enters an unimplemented motion/collapse mode, no result is submitted.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit


_ENTRY = "https://game.y.qq.com/tmegames/web_pages/qm_tonglou/index.html"
_BASE = "https://mapi.y.qq.com/build_tower.BuildTowerApi/"
# 2026-12 发版：入口引用改为 103203/b115f7cd，同步核对了计分表
# (perfect15/good8/warning5/miss0)、判定线 (0.9/0.7/0.6) 与
# TowerStatus(normal=0/collapse=1)，与本模块实现一致。
_ASSETS = (
    ("js/index.web.103203.b115f7cd.js",
     "8d50f9eb5beae5b4f0089a38194272e217704b8f3a5289d645346f2e388ce381"),
    ("index.web.2f1b0198.css",
     "690969b425cbc10a6860de9d04b133bc9093729cc28ec98821b40cdc15d3c913"),
)
_SCORES = {"perfect": 15, "good": 8, "warning": 5, "miss": 0}


class TowerGameError(Exception):
    def __init__(self, message, *, changed=False, readback=None):
        super().__init__(message)
        self.changed = changed
        # Numeric snapshots only; never keep order IDs, responses or auth data.
        self.readback = readback or {}


def _integer(value, minimum=0, maximum=9_000_000_000_000):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise TowerGameError("盖楼数字配置不完整，未继续操作")
    return value


def _wire_number(value):
    if isinstance(value, str) and re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        value = float(value)
    if type(value) not in (int, float) or not math.isfinite(value):
        raise TowerGameError("盖楼落点规则未覆盖，不提交结果")
    return value


def parse_tower_target(url: str) -> str:
    try:
        if (not isinstance(url, str) or not 1 <= len(url) <= 4096
                or any(ord(c) < 32 or ord(c) == 127 for c in url)):
            raise ValueError
        parsed = urlsplit(url.replace("&amp;", "&"))
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=20)
        allowed = {"singerId", "source", "type", "_hidehd", "_miniplayer",
                   "_button", "_fontscale"}
        if (parsed.scheme != "https" or parsed.hostname != "game.y.qq.com"
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.fragment or len(parsed.query) > 2048
                or parsed.path != "/tmegames/web_pages/qm_tonglou/index.html"
                or set(query) - allowed or any(len(v) != 1 for v in query.values())
                or query.get("source") != ["medal"]
                or query.get("type", ["xzgl"]) != ["xzgl"]):
            raise ValueError
        target = query.get("singerId", [""])[0]
        if not re.fullmatch(r"[0-9]{1,20}", target) or int(target) <= 0:
            raise ValueError
        return target
    except (TypeError, ValueError):
        raise TowerGameError("盖楼入口缺少有效的官方勋章活动参数") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TowerHTTP:
    def __init__(self, client):
        self.cookie, self.uin = client.cookie, str(client.uin)
        from modules.qq_tasks.core import QQ_UA
        self.user_agent = getattr(client, "user_agent", QQ_UA)

    def request(self, method, data):
        if method not in ("GetStartPage", "GenerateOrderID", "StartGame", "SettleGame"):
            raise TowerGameError("盖楼接口尚未核对")
        changed = method != "GetStartPage"
        headers = {"Cookie": self.cookie, "User-Agent": self.user_agent,
                   "Origin": "https://game.y.qq.com", "Referer": _ENTRY,
                   "Content-Type": "application/json", "X-Auth-App-ID": "201915",
                   "X-Auth-Ticket": self.cookie, "X-Auth-Uid": self.uin,
                   "x-gopen-app-id": "30000061", "devopsid": "0"}
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        try:
            req = urllib.request.Request(_BASE + method, data=body, headers=headers)
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=15) as response:
                if (response.status != 200 or any(response.headers.get(key) not in (None, "", "0")
                        for key in ("x-error-code", "grpc-status"))):
                    raise ValueError
                raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    raise ValueError
                result = json.loads(raw)
            if (not isinstance(result, dict) or result.get("verifyUrl")
                    or any(key in result and result[key] not in (0, "0")
                           for key in ("code", "error_code", "errCode"))):
                raise ValueError
            return result
        except Exception:
            raise TowerGameError("盖楼HTTP响应未确认，已停止且未重试", changed=changed) from None


def _state(http, target):
    data = http.request("GetStartPage", {"ObjectID": target})
    # Protobuf JSON omits zero-valued scalars (and empty nested messages).
    total = data.get("TotalData", {})
    if not isinstance(total, dict):
        raise TowerGameError("盖楼免费次数或累计数据不完整，未开始游戏")
    return {"remaining": _integer(data.get("LeftPlayTimes", 0), maximum=10),
            "floor": _integer(total.get("TotalFloor", 0)),
            "score": _integer(total.get("TotalScore", 0))}


def _verify_assets():
    """Pin both the current entry references and exact production rule bytes."""
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(_ENTRY, timeout=20) as response:
            if response.status != 200:
                raise ValueError
            entry = response.read(200_001)
            if len(entry) > 200_000:
                raise ValueError
        for name, digest in _ASSETS:
            if name.encode() not in entry:
                raise ValueError
            url = _ENTRY.rsplit("/", 1)[0] + "/" + name
            with opener.open(url, timeout=25) as response:
                if response.status != 200:
                    raise ValueError
                raw = response.read(1_000_001)
            if len(raw) > 1_000_000 or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError
    except Exception:
        raise TowerGameError("盖楼官方JS/CSS规则版本校验失败，未开局") from None


def _rules(data):
    rule = data.get("Rule")
    if rule is None:
        rule = {}
    if not isinstance(rule, dict):
        raise TowerGameError("盖楼开局规则不完整，不提交结果")
    hearts = _integer(rule.get("HitPoint") or 3, minimum=1, maximum=3)
    # The official controller uses nullish coalescing here (not truthiness):
    # omitted/null means 1, while a server-provided zero disables revival.
    revive_value = rule.get("MaxReviveTimes")
    revive = _integer(1 if revive_value is None else revive_value, maximum=5)
    # Low-floor collapse still depends on the server's landing-angle table.
    entries = rule.get("TowerLandingConfList") or []
    if not isinstance(entries, list):
        raise TowerGameError("盖楼落点规则未覆盖，不提交结果")
    angles = []
    for item in entries:
        if not isinstance(item, dict):
            raise TowerGameError("盖楼落点规则未覆盖，不提交结果")
        start = _integer(item.get("StartFloor", 0))
        normal = _wire_number(item.get("NormalLandingAngle", 0))
        danger = _wire_number(item.get("DangerLandingAngle", 0))
        if normal > 0 or danger > 0:
            angles.append((start, normal, danger))
    angles.sort(key=lambda item: item[0])
    if angles:
        for floor in range(4):
            selected = [a for a in angles if a[0] <= floor]
            active = selected[-1] if selected else angles[0]
            if active[1:] != (0.8, 1):
                raise TowerGameError("盖楼当前低楼层规则未覆盖，不提交结果")
    return hearts, revive


def _judgement(overlap):
    return ("perfect" if overlap >= .9 else "good" if overlap >= .7
            else "warning" if overlap >= .6 else "miss")


def _collapse(blocks, candidate, angle):
    if not blocks:
        return False
    foundation = blocks[0]["collapse"]
    total = candidate - foundation
    for block in blocks[max(1, len(blocks) - 9):]:
        total += block["collapse"] - foundation
    average = total / min(len(blocks), 10)
    return abs(average) >= 200 / (2 + len(blocks) / 20 + .65 * angle)


class _TowerGame:
    """Headless geometry for the pinned no-wind, no-wobble early floors."""
    def __init__(self, hearts, revive, *, clock=None, sleep=None):
        _integer(hearts, minimum=1, maximum=3)
        _integer(revive, maximum=5)
        self.clock, self.sleep = clock or time.monotonic, sleep or time.sleep
        self.started = self.clock()
        self.hearts, self.max_revive = hearts, revive
        self.floor, self.score, self.blocks, self.trace = 0, 0, [], []
        self.phase = "playing"
        self.wobble = 0
        self.swing_phase, self.next_direction = -math.pi / 2 + .08, 1

    def _wait(self, seconds):
        end = self.clock() + seconds
        for _ in range(10_000):
            now = self.clock()
            if now >= end:
                return
            if now - self.started > 60:
                break
            self.sleep(min(.05, end - now))
        raise TowerGameError("盖楼实际计时异常，不提交结果")

    def _swing(self):
        elapsed, last = 0.0, None
        for _ in range(1000):
            self._wait(1 / 60)
            now = self.clock()
            if last is not None:
                delta = min(32, (now - last) * 1000)
                elapsed += delta
                self.swing_phase += delta * 2 * math.pi / 3400
            last = now
            if elapsed >= 80:
                return
        raise TowerGameError("盖楼实际摆动计时异常，不提交结果")

    def drop(self):
        if self.phase != "playing" or self.floor >= 4:
            raise TowerGameError("盖楼进入未覆盖的摆动/风规则，不提交结果")
        self._swing()
        angle = float(f"{math.sin(self.swing_phase) * 18:.3f}")
        radians = math.radians(angle)
        # CSS page width is 3.75 rem. At root 100 px it is 375 px and the
        # runtime scale is 375/780. Crane top is -0.48077 rem;
        # hanging top is 500*scale and height .96154 rem. Normalize all
        # geometry to the 780 design units, including the official extra
        # 68*sin(angle) release drift, without a DOM or native client.
        rem, width = 208.0, .96154 * 208
        origin_x = (-.29567 + .59135 / 2) * rem
        centre_y = 500 + width / 2
        offset = origin_x - centre_y * math.sin(radians) + 68 * math.sin(radians)
        # The cloned CSS width retains its fractional part, contributing
        # a half-width difference relative to the integer offsetWidth.
        # Use the real 375 px CSS layout: offsetWidth rounds 96.154 to 96,
        # then normalize the cloned centre back to the 780 design units.
        offset += (width - 96 / (375 / 780)) / 2
        target = self.blocks[-1]["offset"] if self.blocks else 0
        landing = offset - target
        overlap = max(0.0, 1 - abs(landing) / width)
        judgement = "perfect" if not self.blocks else _judgement(overlap)
        self._wait(.480)
        candidate = self.blocks[-1]["collapse"] + landing if self.blocks else 0
        if judgement != "miss" and _collapse(self.blocks, candidate, 1 if self.wobble else .8):
            raise TowerGameError("盖楼进入未覆盖的倒塌动画，不提交结果")
        success = judgement != "miss"
        if success:
            self._wait(.160)
            self.floor += 1
            self.score += _SCORES[judgement]
            self.blocks.append({"offset": offset, "collapse": candidate})
        else:
            self.hearts -= 1
        if judgement == "perfect":
            self.wobble = 0
        elif judgement == "warning":
            self.wobble = 1
        self.trace.append({"angle": angle, "offset": offset, "overlap": overlap,
                           "judgement": judgement, "floor": self.floor,
                           "score": self.score, "hearts": self.hearts})
        if self.floor >= 4:
            raise TowerGameError("盖楼实际进入第4层摆动，未提交未复现的结果")
        if self.hearts == 0:
            # Official giveUpRevive changes revive -> settling without an ad.
            self.phase = "revive" if self.max_revive else "settling"
            if self.phase == "revive":
                self.phase = "settling"
            return
        if not success:
            self._wait(1.1 if overlap > 0 else .9)
        self.swing_phase = self.next_direction * math.pi / 2 + .08
        self.next_direction *= -1

    def play(self):
        for _ in range(20):
            self.drop()
            if self.phase == "settling" and self.hearts == 0:
                # 官方 settleGame 用 TowerStatus = collapsed ? 1 : 0；
                # 心数归零即塔倒，必须如实上报，否则服务端可能不算这次参与。
                return {"floor": self.floor, "score": self.score,
                        "elapsed_ms": int((self.clock() - self.started) * 1000),
                        "drops": len(self.trace), "collapsed": True}
        raise TowerGameError("盖楼未自然结束，不提交或截断游戏结果")


def play_free_tower_game(client, object_id: str) -> dict:
    """Run at most one free game; never replenish stamina or retry writes."""
    if (not isinstance(object_id, str) or not re.fullmatch(r"[0-9]{1,20}", object_id)
            or int(object_id) <= 0):
        raise TowerGameError("盖楼活动参数无效")
    http = TowerHTTP(client)
    before = _state(http, object_id)
    if before["remaining"] == 0:
        return {"ok": True, "verified": True, "already": True, "played": 0,
                "remaining": 0, "earned": 0, "msg": "今日盖楼免费体力已用完（HTTP确认）"}
    _verify_assets()
    readback = {"before": dict(before), "settled_confirmed": False}
    try:
        order = http.request("GenerateOrderID", {}).get("OrderID")
        if not isinstance(order, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", order):
            raise TowerGameError("盖楼开局凭证不完整，不重复开局")
        start = http.request("StartGame", {"OrderID": order, "ObjectID": object_id,
                                           "Source": "medal"})
        hearts, revive = _rules(start)
        result = _TowerGame(hearts, revive).play()
        readback["result"] = {key: result[key] for key in ("floor", "score", "elapsed_ms", "drops")
                              if type(result.get(key)) is int}
        settled = http.request("SettleGame", {"OrderID": order, "SettleInfo": {
            "Score": str(result["score"]), "Floor": str(result["floor"]),
            "TowerStatus": 1 if result.get("collapsed") else 0}})
        data = settled.get("SettleData")
        if (not isinstance(data, dict) or _integer(settled.get("SettleStatus")) != 1
                or _integer(data.get("Score")) != result["score"]
                or _integer(data.get("Floor")) != result["floor"]):
            raise TowerGameError("盖楼实际结果与服务器结算不一致，未确认完成")
        readback["settled_confirmed"] = True
        earned = _integer(data.get("RewardNum", 0))
        # Only a complete but stale homepage permits another read. Any HTTP
        # or parsing exception exits immediately, without retrying any write.
        for delay in (0, 1, 2):
            if delay:
                time.sleep(delay)
            after = _state(http, object_id)
            readback["after"] = dict(after)
            if (after["remaining"] == before["remaining"] - 1
                    and after["floor"] >= before["floor"] + result["floor"]
                    and after["score"] >= before["score"] + result["score"]):
                break
        else:
            raise TowerGameError("盖楼已提交实际结果，免费体力或累计数据尚未确认")
        return {"ok": True, "verified": True, "already": False, "played": 1,
                "remaining": after["remaining"], "earned": earned, **result,
                "msg": (f"HTTP免费盖楼自然结束：{result['floor']}层 / {result['score']}分，"
                        f"服务器确认奖励{earned}")}
    except TowerGameError as exc:
        exc.changed = True
        exc.readback = readback
        raise
    except Exception:
        raise TowerGameError("盖楼本局操作未确认，未重开或重复结算",
                             changed=True, readback=readback) from None
