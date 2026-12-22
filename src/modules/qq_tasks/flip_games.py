"""HTTP flip-game client with the official local memory-game rules.

The production H5 shuffles and compares cards locally. Its only gameplay
requests are StartFlipGame, a half-way progress report, and FinishFlipGame.
This client derives every reported value from an independently played board;
there are no browser, native-app or synthetic-score dependencies.
"""
from __future__ import annotations

import math
import random
import re
import time
from collections import defaultdict
from urllib.parse import parse_qs, urlsplit


MODULE = "music.singercard.gamesvr"
EASY_DIFFICULTY = 1
EASY_MAX_PAIRS = 6
REVEAL_SECONDS = 0.20
COMPARE_SECONDS = 0.05
MISMATCH_SECONDS = 1.0
WIN_SECONDS = 0.80


class FlipGameError(Exception):
    pass


def _integer(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        return int(value)
    return None


def _valid_target(issue, biz):
    if not isinstance(issue, str) or not isinstance(biz, str):
        return False
    pattern = {"singermedal": r"[0-9]{1,20}",
               "medalcard": r"[0-9]{1,20}-[0-9]{1,10}"}.get(biz)
    return bool(pattern and re.fullmatch(pattern, issue))


def parse_flip_target(url: str) -> tuple[str, str]:
    """Parse only inspected production entries and explicit business IDs."""
    try:
        if (not isinstance(url, str) or not 1 <= len(url) <= 4096
                or any(ord(character) < 32 or ord(character) == 127
                       for character in url)):
            raise ValueError
        parsed = urlsplit(url)
        if len(parsed.query) > 2048:
            raise ValueError
        query = parse_qs(parsed.query, keep_blank_values=True)
        allowed = {"issue", "biz", "_hidehd", "_miniplayer", "_fontscale",
                   "_button", "actid"}
        if (parsed.scheme != "https" or parsed.hostname != "y.qq.com"
                or parsed.port not in (None, 443) or parsed.username
                or parsed.password or parsed.fragment
                or parsed.path != "/m/client/starlight_game/index.html"
                or set(query) - allowed
                or any(len(values) != 1 for values in query.values())):
            raise ValueError
        issue = query.get("issue", [""])[0]
        biz = query.get("biz", [""])[0]
        if not _valid_target(issue, biz):
            raise ValueError
        return issue, biz
    except (TypeError, ValueError):
        raise FlipGameError("翻卡任务入口缺少有效的官方活动参数") from None


def _call(client, method, param):
    try:
        return client._medal_call(MODULE, method, param)
    except Exception:
        raise FlipGameError("翻卡HTTP请求未确认，停止本次操作，不重试或开始下一局") from None


def _state(client, issue, biz):
    code, data = _call(client,
        "GetFlipGameConfig", {"issue": issue, "biz": biz})
    if code != 0 or not isinstance(data, dict):
        raise FlipGameError("翻卡状态读取失败，不自动重开游戏")
    config, user = data.get("config"), data.get("userState")
    if not isinstance(config, dict) or not isinstance(user, dict):
        raise FlipGameError("翻卡免费次数信息不完整，未继续游戏")
    values = {key: _integer(user.get(key)) for key in (
        "todayPlayedCount", "todayRemainCount", "todayFreePlayUsed",
        "todayDebrisTotal", "globalTodayRemainCount")}
    free = _integer(config.get("dailyFreePlayCount"))
    begin, end = _integer(config.get("beginTime")), _integer(config.get("endTime"))
    if (any(v is None or v < 0 for v in values.values())
            or free is None or free < 0 or begin is None or end is None
            or _integer(config.get("enable")) != 1 or not begin <= time.time() < end):
        raise FlipGameError("翻卡活动或免费次数状态不明确，未继续游戏")
    values["free"] = max(0, min(
        free - values["todayFreePlayUsed"], values["todayRemainCount"],
        values["globalTodayRemainCount"]))
    if values["free"]:
        difficulties = config.get("difficulties")
        if (not isinstance(difficulties, list)
                or not any(isinstance(item, dict)
                           and _integer(item.get("difficulty")) == EASY_DIFFICULTY
                           for item in difficulties)):
            raise FlipGameError("翻卡活动未明确提供简单难度，未开始游戏")
    return values


def _card_face(resource):
    if not isinstance(resource, dict):
        raise FlipGameError("翻卡牌面资源结构异常，本局未继续结算")
    card_id = resource.get("cardID")
    if card_id and type(card_id) in (str, int):
        return "card", type(card_id).__name__, card_id
    image = resource.get("thumbnailImgLink")
    if isinstance(image, str) and image:
        return "image", image
    raise FlipGameError("翻卡牌面缺少可比较的资源，本局未继续结算")


class _MemoryGame:
    """Authoritative local board; a solver sees faces only after reveal()."""

    def __init__(self, resources, total_time_sec, *, rng=None, clock=None, sleep=None):
        if (not isinstance(resources, list) or not 1 <= len(resources) <= 100
                or _integer(total_time_sec) is None
                or not 1 <= _integer(total_time_sec) <= 300):
            raise FlipGameError("翻卡开局缺少有效牌面或时限，不提交结算")
        faces = [_card_face(item) for item in resources]
        shuffle = rng if rng is not None else random.SystemRandom()
        shuffle.shuffle(faces)
        faces = faces[:EASY_MAX_PAIRS]
        self.__board = faces + faces
        shuffle.shuffle(self.__board)
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._started = self._clock()
        self._deadline = self._started + _integer(total_time_sec)
        self._open = None
        self._matched = set()
        self.steps = 0
        self.matches = 0
        self.total_pairs = len(faces)
        self.size = len(self.__board)

    @property
    def won(self):
        return self.matches == self.total_pairs

    @property
    def elapsed_ms(self):
        # The official H5 reports (totalTimeSec - remainingWholeSeconds) * 1000.
        return int(max(0, self._clock() - self._started)) * 1000

    def is_matched(self, index):
        return index in self._matched

    def _wait(self, seconds):
        self._sleep(seconds)
        if self._clock() >= self._deadline:
            raise FlipGameError("翻卡实际配对超过本局时限，不提交胜利结算")

    def reveal(self, index):
        if (type(index) is not int or not 0 <= index < self.size or self.won
                or index in self._matched or index == self._open):
            raise FlipGameError("翻卡引擎拒绝重复、已匹配或非法翻牌")
        self._wait(REVEAL_SECONDS)
        face = self.__board[index]
        if self._open is None:
            self._open = index
            return face
        first = self._open
        self.steps += 1
        self._wait(COMPARE_SECONDS)
        if self.__board[first] == face:
            self._matched.update((first, index))
            self.matches += 1
        else:
            self._wait(MISMATCH_SECONDS)
        self._open = None
        if self.won:
            self._wait(WIN_SECONDS)
        return face


def _solve_game(game, report_progress):
    """Remember only revealed faces, rather than looking into the board."""
    unseen = set(range(game.size))
    known = {}
    reported = False
    while not game.won:
        remembered = defaultdict(list)
        for index, face in known.items():
            if not game.is_matched(index):
                remembered[face].append(index)
        pair = next((positions[:2] for positions in remembered.values()
                     if len(positions) >= 2), None)
        if pair:
            first, second = pair
            known[first] = game.reveal(first)
        else:
            if not unseen:
                raise FlipGameError("已揭示牌面无法组成配对，不提交结算")
            first = min(unseen)
            unseen.remove(first)
            face = game.reveal(first)
            known[first] = face
            candidates = [index for index in remembered.get(face, [])
                          if index != first]
            if candidates:
                second = candidates[0]
            elif unseen:
                second = min(unseen)
                unseen.remove(second)
            else:
                raise FlipGameError("已揭示牌面无法组成配对，不提交结算")
        known[second] = game.reveal(second)
        if not reported and game.matches >= math.ceil(game.total_pairs * 0.5):
            report_progress(game.matches, game.total_pairs)
            reported = True
    return {"usedSteps": game.steps, "usedTimeMS": game.elapsed_ms,
            "matched_pairs": game.matches}


def _play_one(client, issue, biz):
    base = {"issue": issue, "biz": biz}
    code, data = _call(client,
        "StartFlipGame", {**base, "difficulty": EASY_DIFFICULTY})
    if code != 0 or not isinstance(data, dict):
        raise FlipGameError("翻卡开局未成功，不自动重试或看广告")
    game_id = data.get("gameID")
    if not isinstance(game_id, str) or not game_id or len(game_id) > 256:
        raise FlipGameError("翻卡开局凭证不完整，不重复开局")
    game = _MemoryGame(data.get("cardResources"), data.get("totalTimeSec"))

    def progress(matches, pairs):
        code, _ = _call(client, "ReportFlipGameProgress", {
            **base, "gameID": game_id, "difficulty": EASY_DIFFICULTY,
            "progressPercent": math.floor(matches / pairs * 100 + 0.5),
            "matchedPairNum": matches})
        if code != 0:
            raise FlipGameError("本局实际进度未被服务器接受，不重复上报或重开")

    result = _solve_game(game, progress)
    code, settled = _call(client, "FinishFlipGame", {
        **base, "gameID": game_id, "usedSteps": result["usedSteps"],
        "usedTimeMS": result["usedTimeMS"]})
    if code != 0 or not isinstance(settled, dict):
        raise FlipGameError("本局实际配对已提交，但结算未确认，不重试或开始下一局")
    return result


def play_free_flip_games(client, issue: str, biz: str, max_games: int = 3) -> dict:
    """Play measured local games using HTTP and confirm account-side awards."""
    if (not _valid_target(issue, biz) or type(max_games) is not int
            or not 1 <= max_games <= 3):
        raise FlipGameError("翻卡活动参数无效")
    current = _state(client, issue, biz)
    start = current.copy()
    games = 0
    for _ in range(min(max_games, current["free"])):
        _play_one(client, issue, biz)
        after = _state(client, issue, biz)
        if (after["todayPlayedCount"] != current["todayPlayedCount"] + 1
                or after["todayFreePlayUsed"] != current["todayFreePlayUsed"] + 1
                or after["todayDebrisTotal"] <= current["todayDebrisTotal"]):
            raise FlipGameError("翻卡已实际游玩，但局数或奖励尚未确认，不重复开始")
        games += 1
        current = after
        if not current["free"]:
            break
    earned = current["todayDebrisTotal"] - start["todayDebrisTotal"]
    unit = "乐迷值" if biz == "singermedal" else "次抽卡机会"
    return {"ok": True, "verified": True, "played": games,
            "already": games == 0, "earned": earned, "remaining": current["free"],
            "today_played": current["todayPlayedCount"],
            "msg": (f"HTTP免费翻卡完成 {games} 局，服务器确认获得 {earned} {unit}"
                    if games else "今日免费翻卡次数已用完")}
