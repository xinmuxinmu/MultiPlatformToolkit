"""Pure official match-card generation and legal three-match replay.

This module has no network, login, game settlement, ads, or account operations.
The production OfficialMapAdapter assigns a fresh client-side random deck to a
fixed public map; it does not receive a board seed from StartGame. A solver may
plan moves on that one board but must never regenerate it to seek an easy board.
Source: qm_match_card/assets/main/index.62521.js, pinned in the research note.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import random
import time


MAP_ASSETS = {
    1: ("assets/resources/import/28/28ef27df-90c9-4dfa-b901-a53570128eb4.f4d81.json",
        "71417f17c080dae5edbf4ac3f25b38657165d9e589c3c1bd57d3209eb5448534"),
    2: ("assets/resources/import/78/783ca031-46ad-4ccc-baf3-1fd618b5d9bf.22d2e.json",
        "8131b677b409e5b8d6a3f5f4348510cc7acc1b42a8b7b65c5947d38b38e4b218"),
}
CLICK_FLIGHT_SECONDS = 11 / 24
MATCH_FADE_SECONDS = 0.4  # Logical removal happens before this parallel fade.
# Modern production board entry runs while the level clock is active.
ENTRY_SECONDS = {1: 2 / 3, 2: 0.25}
# The level clock pauses across the upgrade popup; the session heartbeat does not.
UPGRADE_ENTER_SECONDS = 34 / 24
UPGRADE_DISMISS_SECONDS = 0.12


class MatchRulesError(Exception):
    pass


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise MatchRulesError("卡了个卡数字配置异常")
    return value


def parse_map_asset(raw: bytes, level: int) -> dict:
    """Accept only the exact public production map, never a mock or edited map."""
    if level not in MAP_ASSETS or not isinstance(raw, bytes):
        raise MatchRulesError("卡了个卡地图参数异常")
    if hashlib.sha256(raw).hexdigest() != MAP_ASSETS[level][1]:
        raise MatchRulesError("卡了个卡官方地图版本已变化")
    try:
        result = json.loads(raw)[5][0][2]
    except (ValueError, TypeError, IndexError):
        raise MatchRulesError("卡了个卡官方地图结构异常") from None
    if not isinstance(result, dict) or not isinstance(result.get("levelData"), dict):
        raise MatchRulesError("卡了个卡官方地图结构异常")
    return result


def _draw_index(count, rng):
    value = _number(rng())
    if not 0 <= value < 1:
        raise MatchRulesError("卡了个卡随机源异常")
    return math.floor(count * value)


def _face(card):
    if not isinstance(card, dict) or not str(card.get("CardID", "")).strip():
        raise MatchRulesError("卡了个卡牌面标识缺失")
    if not str(card.get("ThumbnailImgLink", "")).strip():
        raise MatchRulesError("卡了个卡牌面资源缺失")
    return str(card["CardID"])


def build_face_deck(card_list, count, level, rng=random.random):
    """Port OfficialMapAdapter's exact draw counts and Math.random call order."""
    if (type(count) is not int or count <= 0 or count % 3
            or level not in (1, 2) or not isinstance(card_list, list) or not card_list):
        raise MatchRulesError("卡了个卡牌组配置异常")
    groups = count // 3
    if level == 1:
        pool_count = min(4, groups)
        cards = card_list[:pool_count]
        faces = [_face(c) for c in cards]
        # The production code creates pool_count entries even if CardList is short.
        source = [faces[i % len(faces)] for i in range(pool_count)]
        deck = [source[i % len(source)] for i in range(groups) for _ in range(3)]
        for i in range(len(deck) - 1, 0, -1):
            j = _draw_index(i + 1, rng)
            deck[i], deck[j] = deck[j], deck[i]
        return deck
    faces = [_face(c) for c in card_list[:min(15, groups)]]
    output, done, previous = [], 0, ""
    for end, pool in ((0.1, 4), (0.3, 8), (0.55, 12), (1, 15)):
        # JS Math.round uses floor(x + .5), unlike Python ties-to-even.
        until = groups if end == 1 else min(groups, max(done, math.floor(groups * end + 0.5)))
        limit = min(pool, 105, len(faces))
        remaining = [faces[i % limit] for i in range(done, until) for _ in range(3)]
        while remaining:
            candidates = [face for face in remaining if face != previous] or remaining
            chosen = candidates[_draw_index(len(candidates), rng)]
            remaining.pop(remaining.index(chosen))
            output.append(chosen)
            previous = chosen
        done = until
    return output


@dataclass(frozen=True)
class Card:
    id: str
    face: str
    x: float
    y: float
    layer: int
    width: float
    height: float


def build_board(raw_map, level_info, biz="lyrics", rng=random.random):
    if biz not in ("lyrics", "star") or not isinstance(level_info, dict):
        raise MatchRulesError("卡了个卡业务配置异常")
    level = level_info.get("LevelNo")
    if type(level) is not int or level not in (1, 2):
        raise MatchRulesError("卡了个卡关卡配置异常")
    try:
        layers = raw_map["levelData"]
        geometry = [card for key in sorted(layers, key=int) for card in layers[key]]
    except (KeyError, TypeError, ValueError):
        raise MatchRulesError("卡了个卡地图配置异常") from None
    if len(geometry) != (12 if level == 1 else 315):
        raise MatchRulesError("卡了个卡地图张数与生产版本不符")
    deck = build_face_deck(level_info.get("CardList"), len(geometry), level, rng)
    if level == 2:
        geometry = sorted(geometry, key=lambda card: -_number(card["layerNum"]))
    scale = 1.8 if level == 1 else 1
    width, height = (69, 114) if biz == "lyrics" else (77, 108)
    result = []
    for item, face in zip(geometry, deck):
        identity = item.get("id")
        layer = _number(item.get("layerNum"))
        if not isinstance(identity, str) or not identity or layer < 0 or int(layer) != layer:
            raise MatchRulesError("卡了个卡地图标识异常")
        result.append(Card(identity, face, 10 * _number(item.get("rolNum")),
                           10 * _number(item.get("rowNum")), int(layer),
                           width * scale, height * scale))
    if len({card.id for card in result}) != len(result):
        raise MatchRulesError("卡了个卡地图标识重复")
    return tuple(result)


def blocking_masks(cards):
    """CardBoardRenderer: intersecting higher layer, or later equal-layer card."""
    masks = []
    for i, card in enumerate(cards):
        mask = 0
        for j, other in enumerate(cards):
            above = other.layer > card.layer or (other.layer == card.layer and j > i)
            intersects = (abs(other.x - card.x) <= (other.width + card.width) / 2
                          and abs(other.y - card.y) <= (other.height + card.height) / 2)
            if above and intersects:
                mask |= 1 << j
        masks.append(mask)
    return tuple(masks)


def replay(cards, moves):
    """Validate a sequential arrival schedule; return facts, never a server result."""
    blockers = blocking_masks(cards)
    alive, tray, eliminated, peak, selected = (1 << len(cards)) - 1, {}, 0, 0, 0
    for index in moves:
        if (type(index) is not int or not 0 <= index < len(cards)
                or not alive & (1 << index) or blockers[index] & alive):
            raise MatchRulesError("卡了个卡回放包含被遮挡或重复的动作")
        if sum(tray.values()) >= 7:
            raise MatchRulesError("卡了个卡回放在满槽后继续动作")
        face = cards[index].face
        tray[face] = tray.get(face, 0) + 1
        selected += 1
        alive ^= 1 << index
        peak = max(peak, sum(tray.values()))
        if tray[face] == 3:
            del tray[face]
            eliminated += 3
        if sum(tray.values()) >= 7:
            raise MatchRulesError("卡了个卡回放卡槽已满")
    return {"cleared": alive == 0 and not tray, "selected": selected,
            "eliminated": eliminated, "remaining": alive.bit_count(), "peak_slots": peak}


def solve(cards, *, max_nodes=100_000, max_seconds=5.0):
    """Bounded planning on one immutable board; None means no plan within budget."""
    if type(max_nodes) is not int or max_nodes < 1 or _number(max_seconds) <= 0:
        raise MatchRulesError("卡了个卡求解预算异常")
    blockers = blocking_masks(cards)
    all_mask = (1 << len(cards)) - 1
    covered = [[] for _ in cards]
    for target, mask in enumerate(blockers):
        while mask:
            bit = mask & -mask
            covered[bit.bit_length() - 1].append(target)
            mask ^= bit
    faces = {face: i for i, face in enumerate(dict.fromkeys(c.face for c in cards))}
    face_ids = [faces[c.face] for c in cards]
    tray, dead, path = [0] * len(faces), set(), []
    deadline, visited = time.monotonic() + max_seconds, 0

    def visit(alive, used):
        nonlocal visited
        visited += 1
        if visited > max_nodes or (visited % 128 == 0 and time.monotonic() >= deadline):
            raise TimeoutError
        if not alive:
            return used == 0
        if alive in dead:
            return False
        available = [i for i in range(len(cards)) if alive & (1 << i) and not blockers[i] & alive]
        # Prefer completing triples; then opening the most still-covered cards.
        def priority(i):
            face = face_ids[i]
            opened = sum(1 for j in covered[i]
                         if alive & (1 << j) and blockers[j] & alive == (1 << i))
            return (tray[face], opened, cards[i].layer)
        available.sort(key=priority, reverse=True)
        for i in available:
            face = face_ids[i]
            old = tray[face]
            new_used = used - 2 if old == 2 else used + 1
            if new_used >= 7:
                continue
            tray[face] = 0 if old == 2 else old + 1
            path.append(i)
            if visit(alive ^ (1 << i), new_used):
                return True
            path.pop()
            tray[face] = old
        dead.add(alive)  # Tray counts are determined by the removed-card set modulo 3.
        return False

    try:
        found = visit(all_mask, 0)
    except TimeoutError:
        return None
    if not found:
        return None
    result = tuple(path)
    if not replay(cards, result)["cleared"]:
        raise MatchRulesError("卡了个卡求解回放未清场")
    return result
