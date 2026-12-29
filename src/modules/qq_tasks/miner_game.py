"""Play one free star-miner game using the official page's visible controls.

The page owns the clock, movement, rules, authentication and settlement.  This
adapter reads rendered geometry and sends normal clicks.  A local day marker
prevents replay after an interrupted start.  Card balance is read independently
before and after the page closes.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import parse_qs, urlsplit


HOST = "game.y.qq.com"
PATH = "/tmegames/web_pages/qm_star_miner/index.html"
_POOL = re.compile(r"[1-9][0-9]{0,19}-[1-9][0-9]{0,9}")
_ENERGY = re.compile(r"体力值剩余([0-9]{1,3})，每1局消耗1个体力值")
_REWARD = re.compile(r"恭喜[！!]\s*(?:抽卡机会|抽卡次数)\s*[+＋]\s*([0-9]{1,5})")


class MinerGameError(Exception):
    def __init__(self, message, *, changed=False, readback=None):
        super().__init__(message)
        self.changed = changed
        self.readback = readback or {}


def parse_miner_target(url):
    """Accept only the current production lyric-card entry and ordinary pool."""
    try:
        if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 32 for c in url):
            raise ValueError
        parsed = urlsplit(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        allowed = {"CardPoolID", "biz", "_button", "_hidehd", "_miniplayer"}
        pool, = query.get("CardPoolID", [])
        if (parsed.scheme != "https" or parsed.hostname != HOST
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.fragment or parsed.path != PATH or set(query) - allowed
                or query.get("biz") != ["lyric"] or not _POOL.fullmatch(pool)
                or any(len(values) != 1 for values in query.values())
                or any(query.get(key, ["1"]) != ["1"]
                       for key in ("_button", "_hidehd", "_miniplayer"))):
            raise ValueError
        return pool
    except (ValueError, TypeError):
        raise MinerGameError("星光矿工入口或普通卡池参数未确认，未开局") from None


def _task(client, pool):
    from modules.qq_tasks import card_tasks
    try:
        rows = card_tasks._tasks(client, pool)
        candidates = []
        for row in rows:
            if type(row.get("TaskType")) is not int or row["TaskType"] != 16:
                continue
            button = row.get("Btn")
            if not isinstance(button, dict):
                continue
            try:
                target = parse_miner_target(button.get("Scheme"))
            except MinerGameError:
                continue
            if target == pool:
                candidates.append(row)
        row, = candidates
        if (card_tasks._identity(row) is None
                or type(row.get("AchievedTimes")) is not int
                or type(row.get("TotalTimes")) is not int
                or row["AchievedTimes"] != 0 or row["TotalTimes"] != 0
                or row.get("Desc") != "每天免费 1 次；看广告额外 5 次"):
            raise ValueError
        return row
    except Exception:
        raise MinerGameError("星光矿工真实任务或每日免费规则未确认，未开局") from None


def _balance(client, pool):
    from modules.qq_tasks import card_tasks
    try:
        return card_tasks._home(client, pool)
    except Exception:
        raise MinerGameError("星光矿工普通卡池状态或抽卡余额未确认") from None


def _same_account(client, cookies):
    from modules.qq_tasks.core import _uin_of, parse_cookie
    actual = {c["name"]: c["value"] for c in cookies
              if isinstance(c, dict) and isinstance(c.get("name"), str)
              and isinstance(c.get("value"), str)}
    expected = str(getattr(client, "uin", ""))
    saved = parse_cookie(getattr(client, "cookie", ""))
    return bool(expected and expected != "0" and _uin_of(actual) == expected
                and any(actual.get(key) and actual.get(key) == saved.get(key)
                        for key in ("qqmusic_key", "qm_keyst")))


@contextmanager
def _official_page(client, url):
    """Use the toolkit's existing QQ login profile without importing credentials."""
    from app import quick_login
    profile = quick_login.profile_dir("qq_music")
    browser = quick_login.find_browser()
    if not profile.is_dir() or not browser:
        raise MinerGameError("星光矿工需要工具的 QQ 音乐快捷登录窗口，请完成快捷登录后再运行")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise MinerGameError("星光矿工网页组件尚未安装，请修复应用依赖后再运行") from None
    context = None
    try:
        with sync_playwright() as playwright:
            try:
                context = playwright.chromium.launch_persistent_context(
                    str(profile), executable_path=browser, headless=True,
                    viewport={"width": 390, "height": 844},
                    args=["--autoplay-policy=user-gesture-required"])
                if not _same_account(client, context.cookies(f"https://{HOST}/")):
                    raise MinerGameError("星光矿工登录窗口与当前账号不一致，请用当前账号重新快捷登录")
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                yield page
            finally:
                if context is not None:
                    context.close()
    except MinerGameError:
        raise
    except Exception:
        # Browser errors can include authenticated URLs or profile paths.
        raise MinerGameError("星光矿工独立网页未能正常执行，登录窗口占用或页面异常时请稍后核对") from None


def _visible(page, selector):
    item = page.locator(selector).first
    return item if item.is_visible() else None


def _button(page, text):
    item = page.get_by_role("button", name=text, exact=True)
    return item if item.count() == 1 and item.is_visible() and item.is_enabled() else None


def _home_energy(page, *, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        hint = _visible(page, ".home-energy-hint")
        rules = _button(page, "游戏规则")
        if hint is not None and rules is not None:
            found = _ENERGY.search(hint.inner_text())
            if found:
                return int(found[1])
        page.wait_for_timeout(100)
    raise MinerGameError("星光矿工首页未确认免费体力，未点击开始或重试")


_GEOMETRY = """() => {
  const visible = e => {
    if (!e) return null;
    const r=e.getBoundingClientRect(), s=getComputedStyle(e);
    return r.width>0 && r.height>0 && s.display!=='none' &&
      s.visibility!=='hidden' && Number(s.opacity)>0 &&
      r.left>=0 && r.top>=0 && r.right<=innerWidth && r.bottom<=innerHeight
      ? {x:r.x,y:r.y,width:r.width,height:r.height} : null;
  };
  const rig=document.querySelector('.hook-rig--swinging');
  if (!rig) return null;
  const pivot=visible(rig), claw=visible(rig.querySelector('.hook-claw-animated'));
  const targets=Array.from(document.querySelectorAll(
    '.album-card:not(.album-card--wrong):not(.target-hidden):not(.target-carried)'
  )).map(visible).filter(Boolean);
  return pivot && claw ? {pivot,claw,targets} : null;
}"""


def _aim(geometry):
    """Choose a visible card intersected by the currently rendered hook ray."""
    if not isinstance(geometry, dict):
        return None
    try:
        pivot, claw = geometry["pivot"], geometry["claw"]
        x, y = pivot["x"], pivot["y"]
        dx = claw["x"] + claw["width"] / 2 - x
        dy = claw["y"] + claw["height"] / 2 - y
        length = math.hypot(dx, dy)
        if not math.isfinite(length) or length < 5 or dy <= 0:
            return None
        candidates = []
        for target in geometry["targets"]:
            tx = target["x"] + target["width"] / 2
            ty = target["y"] + target["height"] / 2
            distance = abs((tx - x) * dy - (ty - y) * dx) / length
            tolerance = min(target["width"], target["height"]) * 0.28
            if ty > y and (tx-x)*dx + (ty-y)*dy > 0 and distance <= tolerance:
                candidates.append((math.hypot(tx-x, ty-y), tx, ty))
        if candidates:
            _, tx, ty = min(candidates)
            return tx, ty
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    return None


def _play_page(page, pool, mark_started, *, timeout_seconds=420):
    if parse_miner_target(page.url) != pool:
        raise MinerGameError("星光矿工网页卡池与所选任务不一致，未开局")
    energy = _home_energy(page)
    if energy < 1:
        return {"ok": True, "played": 0, "verified": True, "energy_before": 0,
                "state": "no_energy", "msg": "星光矿工今日免费体力已用完"}
    start = _button(page, "开始游戏")
    if start is None:
        raise MinerGameError("星光矿工没有已就绪的免费开局按钮，未开局")
    # Commit before input. An exception or process exit must never replay it.
    mark_started()
    start.click(timeout=2000)
    deadline = time.monotonic() + timeout_seconds
    shots, last_shot = 0, 0.0
    acted_results = set()
    while time.monotonic() < deadline:
        if parse_miner_target(page.url) != pool:
            raise MinerGameError("星光矿工发生页面跳转，本局未重试", changed=True)
        title = _visible(page, ".result-title-text")
        if title is not None:
            text = title.inner_text().strip()
            reward = _REWARD.fullmatch(text)
            if reward or text == "本次未获得奖励，继续挑战吧":
                earned = int(reward[1]) if reward else 0
                home = _button(page, "回到首页")
                if home is None:
                    raise MinerGameError("星光矿工结算页尚未就绪，未重复结算", changed=True)
                home.click(timeout=2000)
                after = _home_energy(page)
                return {"ok": True, "played": 1, "settled": True, "verified": False,
                        "shots": shots, "energy_before": energy, "energy_after": after,
                        "earned": earned, "state": "settled"}
            finish = (_button(page, "结束比赛")
                      or _button(page, "复活次数已用完，结束比赛"))
            card = _visible(page, ".result-score-card")
            signature = (text, card.inner_text() if card is not None else "")
            if signature in acted_results:
                page.wait_for_timeout(100)
                continue
            if finish is not None:
                acted_results.add(signature)
                finish.click(timeout=2000)
            elif text == "闯关成功" and (next_stage := _button(page, "下一关")):
                acted_results.add(signature)
                next_stage.click(timeout=2000)
        elif _visible(page, ".simple-dialog-overlay") is not None:
            raise MinerGameError("星光矿工出现未确认的提示，本局未重试", changed=True)
        elif time.monotonic() - last_shot >= 0.7:
            target = _aim(page.evaluate(_GEOMETRY))
            if target is not None:
                page.mouse.click(*target)
                shots += 1
                last_shot = time.monotonic()
        page.wait_for_timeout(60)
    raise MinerGameError("星光矿工等待结算超时，本局未重试", changed=True)


def _marker_path(client, pool, directory):
    account = str(getattr(client, "uin", ""))
    if not re.fullmatch(r"[0-9]{1,20}", account) or int(account) <= 0:
        raise MinerGameError("星光矿工当前账号身份未确认，未开局")
    fingerprint = hashlib.sha256(account.encode()).hexdigest()[:24]
    day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    return Path(directory) / f"{day}-{fingerprint}-{pool}.json"


def play_free_miner_game(client, pool_id, *, journal_dir=None):
    """Run at most one available free game per account, pool and Beijing date."""
    from modules.qq_tasks import core
    if not isinstance(pool_id, str) or not _POOL.fullmatch(pool_id):
        raise MinerGameError("星光矿工缺少有效普通卡池，未开局")
    marker = _marker_path(client, pool_id, journal_dir or core.HOME / "miner_runs")
    if marker.exists():
        try:
            previous = json.loads(marker.read_text(encoding="utf-8"))
            confirmed = isinstance(previous, dict) and previous.get("verified") is True
        except (OSError, ValueError):
            confirmed = False
        return {"ok": True, "played": 0, "verified": confirmed, "pending": int(not confirmed),
                "state": "already_attempted",
                "msg": ("星光矿工今日免费局已经核实，未重复开局" if confirmed else
                        "星光矿工今日已有开局记录，奖励待核对，未重复开局")}
    before = _balance(client, pool_id)
    task = _task(client, pool_id)
    started = False
    result = None
    error = None

    def mark_started():
        nonlocal started
        if _marker_path(client, pool_id, marker.parent) != marker:
            raise MinerGameError("星光矿工预检期间已跨日，未开局")
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            with marker.open("x", encoding="utf-8") as handle:
                json.dump({"state": "start_attempted", "balance_before": before}, handle)
        except FileExistsError:
            raise MinerGameError("星光矿工今日开局已被其他执行占用，未重复开局") from None
        except OSError:
            raise MinerGameError("星光矿工开局记录未能保存，未开局") from None
        started = True

    try:
        with _official_page(client, task["Btn"]["Scheme"]) as page:
            result = _play_page(page, pool_id, mark_started)
    except Exception as exc:
        error = str(exc) if isinstance(exc, MinerGameError) else "星光矿工页面操作未确认，本局未重试"
    # The browser is closed before this independent read, including failures.
    after = None
    try:
        after = _balance(client, pool_id)
    except MinerGameError:
        error = error or "星光矿工结束后抽卡余额未确认，本局未重试"
    readback = {"balance_before": before, "balance_after": after}
    if error:
        raise MinerGameError(error, changed=started, readback=readback)
    result.update(readback)
    if not started:
        return result
    result["verified"] = bool(result.get("settled") is True
                              and result.get("energy_after") == result.get("energy_before") - 1
                              and type(result.get("earned")) is int
                              and after == before + result["earned"])
    result["ok"] = result["verified"]
    result["msg"] = (f"星光矿工免费游玩 1 局，已核实获得 {result['earned']} 次抽卡机会"
                     if result["verified"] else "星光矿工已游玩，页面奖励与卡池余额尚未一致，未重复开局")
    try:
        from app.file_io import replace_file
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        replace_file(temporary, marker)
    except OSError:
        # The original start marker still protects the day on save failure.
        pass
    return result
