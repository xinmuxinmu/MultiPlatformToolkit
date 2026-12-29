"""Free lyric-card page visits and reports, with server progress reads.

Only numeric jump-task type 6 to the inspected annual-poem page is supported.
The production button reports three fields then opens the page. This adapter
first verifies the real HTTP visit, reports those same fields once, and reads
the task again. Numeric type 2 reports are paced and checked independently.
Neither flow draws cards, buys chances, posts, or simulates shares.
"""
from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from modules.qq_tasks.http_tasks import visit_task_url


_HOME_MODULE = "music.medalCard.MedalCardSrv"
_TASK_MODULE = "music.medalCard.MedalCardTaskSrv"
_PAGE_PATH = "/m/annual_poem/index.html"
_DEFAULT_UA = "MultiPlatformToolkit/HTTP-card-visits"
_AD_REPORT_INTERVAL = 1.6
_AD_PROGRESS_READ_DELAYS = (1.0, 2.0)


class CardTaskError(Exception):
    def __init__(self, message, *, changed=False, code=None):
        super().__init__(message)
        self.changed = changed
        self.code = code if type(code) is int else None


def _text(value, maximum):
    return (isinstance(value, str) and 0 < len(value) <= maximum
            and bool(value.strip())
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _pool(value):
    if (not isinstance(value, str)
            or not re.fullmatch(r"[0-9]{1,20}-[0-9]{1,10}", value)
            or any(int(part) <= 0 for part in value.split("-"))):
        raise CardTaskError("歌词卡任务缺少有效普通卡池")
    return value


def _count(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        value = int(value)
    return value if type(value) is int and 0 <= value <= 999_999_999_999 else None


def _call(client, module, method, param, *, read=True):
    try:
        response = client._medal_call(module, method, param)
        if not isinstance(response, (tuple, list)) or len(response) != 2:
            raise ValueError
        code, data = response
        if type(code) is not int:
            raise ValueError
        if code == 0 and read and not isinstance(data, dict):
            raise ValueError
    except Exception:
        # Transport exceptions and backend text can contain URLs or task proof.
        raise CardTaskError("歌词卡HTTP请求未确认，已停止且未重试") from None
    if code != 0:
        raise CardTaskError(f"歌词卡HTTP请求被拒绝（code={code}），已停止且未重试", code=code)
    return data


def _home(client, pool):
    data = _call(client, _HOME_MODULE, "GetCardHomepage", {"PoolID": pool})
    vip, status = data.get("SVipPoolInfo"), data.get("StatusInfo")
    if (not isinstance(vip, dict) or vip.get("SVipPool") is not False
            or _count(vip.get("SinglePrice")) != 0
            or _count(vip.get("TenPrice")) != 0
            or not isinstance(status, dict) or _count(status.get("Status")) != 0
            or _count(data.get("RemainDraws")) is None):
        raise CardTaskError("普通卡池免费属性、开放状态或次数未确认，未执行访问任务")
    return _count(data["RemainDraws"])


def _tasks(client, pool):
    data = _call(client, _TASK_MODULE, "GetTaskList",
                 {"GroupKeyType": 1, "GroupKey": pool, "From": 1})
    rows = data.get("TaskList")
    # Svip describes the account, not whether this already-checked pool is paid.
    if (type(data.get("Svip")) is not bool or not isinstance(rows, list)
            or len(rows) > 200 or any(not isinstance(row, dict) for row in rows)):
        raise CardTaskError("歌词卡任务列表状态不完整，未继续报告")
    return rows


def _identity(task):
    task_id, unique = task.get("TaskID"), task.get("UniqueID")
    if (type(task_id) is int and 0 < task_id <= 9_223_372_036_854_775_807
            and _text(unique, 512)):
        return task_id, unique
    return None


def _page_url(url):
    if not _text(url, 8192):
        return False
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname == "y.qq.com"
                and parsed.port in (None, 443) and not parsed.username
                and not parsed.password and not parsed.fragment
                and parsed.path == _PAGE_PATH)
    except (TypeError, ValueError):
        return False


def _candidate(task):
    # These fields are actual numeric task enums/counters, not strings or bools.
    if (type(task.get("TaskType")) is not int or task["TaskType"] != 6
            or type(task.get("TotalTimes")) is not int or task["TotalTimes"] != 1
            or type(task.get("AchievedTimes")) is not int or task["AchievedTimes"] != 0
            or _identity(task) is None or not _text(task.get("ExtInfoStr"), 8192)):
        return False
    button = task.get("Btn")
    return isinstance(button, dict) and _page_url(button.get("Scheme"))


def _matching(rows, identity):
    matches = [row for row in rows if _identity(row) == identity]
    return matches[0] if len(matches) == 1 else None


def _cookies(client):
    cookie = getattr(client, "cookie", None)
    if (not isinstance(cookie, str) or not cookie or len(cookie) > 65_536
            or any(ord(c) < 32 or ord(c) == 127 for c in cookie)):
        raise CardTaskError("歌词卡页面缺少有效登录态，未访问或报告")
    parsed = {}
    for part in cookie.split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", name):
            parsed[name] = value
    if not parsed:
        raise CardTaskError("歌词卡页面缺少有效登录态，未访问或报告")
    return parsed


def complete_free_card_visits(client, pool_id):
    """Complete only inspected free page visits; never consume card chances.

    Initial unknown/paid state raises CardTaskError before any write. After an
    attempted report, return safe counts even on uncertainty, independently
    read back once, and do not retry or start another task after an unclear one.
    No task proof, account identifiers, or URLs appear in the returned summary.
    """
    pool = _pool(pool_id)
    before = _home(client, pool)
    rows = _tasks(client, pool)
    cookies = _cookies(client)
    user_agent = getattr(client, "user_agent", _DEFAULT_UA)
    if not _text(user_agent, 1024):
        user_agent = _DEFAULT_UA
    candidates = [row for row in rows if _candidate(row)]
    identities, proofs = set(), set()
    for task in candidates:
        identity = _identity(task)
        if (identity in identities or task["ExtInfoStr"] in proofs
                or _matching(rows, identity) is None):
            raise CardTaskError("歌词卡任务身份或凭据重复，未执行访问任务")
        identities.add(identity)
        proofs.add(task["ExtInfoStr"])

    attempted = visited = done = 0
    errors = []
    verified = True
    balance_after = None
    submitted_proofs = set()
    for original in candidates:
        task = _matching(rows, _identity(original))
        if task is None:
            errors.append("歌词卡待处理任务身份已变化，未继续报告")
            verified = False
            break
        # Earlier reports may have completed another row. Use the latest data,
        # never a previous task's proof or an already-completed task.
        if not _candidate(task):
            continue
        current_candidates = [row for row in rows if _candidate(row)]
        current_proofs = [row["ExtInfoStr"] for row in current_candidates]
        if (task["ExtInfoStr"] in submitted_proofs
                or len(current_proofs) != len(set(current_proofs))):
            errors.append("歌词卡最新任务凭据重复，未继续访问或报告")
            verified = False
            break
        try:
            visit = visit_task_url(task["Btn"]["Scheme"], cookies, user_agent,
                                   url_validator=_page_url)
            if (not isinstance(visit, dict) or visit.get("ok") is not True
                    or visit.get("status") != 200 or visit.get("transport") != "http"):
                raise ValueError
        except Exception:
            errors.append("歌词卡任务页面HTTP访问未确认，未发送任务报告")
            verified = False
            break
        visited += 1
        attempted += 1
        submitted_proofs.add(task["ExtInfoStr"])
        report_failed = False
        try:
            _call(client, _TASK_MODULE, "CgiTaskReport",
                  {"GroupKeyType": 1, "GroupKey": pool,
                   "ExtInfoStr": task["ExtInfoStr"]}, read=False)
        except CardTaskError:
            errors.append("歌词卡任务报告响应未确认，未重试")
            report_failed = True
        try:
            rows = _tasks(client, pool)
        except CardTaskError:
            errors.append("歌词卡任务已尝试报告，服务器进度回读未确认")
            verified = False
            break
        current = _matching(rows, _identity(task))
        if (current is None or type(current.get("TaskType")) is not int
                or current["TaskType"] != 6 or type(current.get("TotalTimes")) is not int
                or current["TotalTimes"] != 1 or type(current.get("AchievedTimes")) is not int
                or current["AchievedTimes"] not in (0, 1)):
            errors.append("歌词卡任务已尝试报告，同一任务进度尚未确认")
            verified = False
            break
        if current["AchievedTimes"] > task["AchievedTimes"]:
            done += 1
        # A zero progress read is known but incomplete; don't report it again.
        if report_failed or current["AchievedTimes"] == task["AchievedTimes"]:
            break

    if attempted:
        try:
            balance_after = _home(client, pool)
        except CardTaskError:
            errors.append("歌词卡任务已尝试报告，卡池次数回读未确认")
            verified = False
    pending = attempted - done
    message = (f"歌词卡免费页面实际访问 {visited} 项，服务器确认完成 {done} 项"
               f"、待确认或未完成 {pending} 项；未消耗抽卡次数")
    if errors:
        message += "；" + "；".join(errors)
    return {"ok": not errors and verified, "attempted": attempted,
            "visited": visited, "done": done, "pending": pending,
            "errors": errors, "verified": verified, "changed": attempted > 0,
            "balance_before": before, "balance_after": balance_after,
            "msg": message}


def _ad_candidate(task):
    if (type(task.get("TaskType")) is not int or task["TaskType"] != 2
            or type(task.get("TotalTimes")) is not int
            or not (0 < task["TotalTimes"] <= 100)
            or type(task.get("AchievedTimes")) is not int
            or not (0 <= task["AchievedTimes"] < task["TotalTimes"])
            or _identity(task) is None
            or not _text(task.get("ExtInfoStr"), 8192)):
        return False
    return True


def _ad_done(task):
    return (type(task.get("TotalTimes")) is int
            and task["TotalTimes"] > 0
            and type(task.get("AchievedTimes")) is int
            and task["AchievedTimes"] >= task["TotalTimes"])


def complete_free_card_ad_reports(client, pool_id):
    """尝试歌词卡 type2 看视频条件上报，并逐次回读服务器进度。

    官方页点击广告后会调用 CgiTaskReport。这里只处理已验证可由当前
    账号推进的 type2 任务；每次上报后必须读到同一任务的进度增长才继续，
    进度暂未变化时仅延迟回读，有限确认后仍未增长或回读失败就停止；
    写请求不重试，不抽卡、不消耗已有抽卡次数。
    """
    pool = _pool(pool_id)
    before = _home(client, pool)
    rows = _tasks(client, pool)
    candidates = [row for row in rows if _ad_candidate(row)]
    identities, proofs = set(), set()
    for task in candidates:
        identity = _identity(task)
        if (identity in identities or task["ExtInfoStr"] in proofs
                or _matching(rows, identity) is None):
            raise CardTaskError("歌词卡看视频任务身份或凭据重复，未执行上报")

        identities.add(identity)
        proofs.add(task["ExtInfoStr"])

    attempted = advanced = 0
    attempted_ids = set()
    completed_ids = set()
    errors = []
    verified = True
    stop_all = False
    stop_reason = ""
    for original in candidates:
        if stop_all:
            break
        identity = _identity(original)
        expected_total = original["TotalTimes"]
        expected_proof = original["ExtInfoStr"]
        while attempted < 100:
            current = _matching(rows, identity)
            if current is None:
                errors.append("歌词卡看视频任务身份已变化，未继续上报")
                verified = False
                stop_all = True
                break
            if (type(current.get("TaskType")) is not int
                    or current["TaskType"] != 2
                    or type(current.get("TotalTimes")) is not int
                    or current["TotalTimes"] != expected_total
                    or type(current.get("AchievedTimes")) is not int
                    or current.get("ExtInfoStr") != expected_proof):
                errors.append("歌词卡看视频任务状态或凭据已变化，停止继续上报")
                verified = False
                stop_all = True
                break
            if _ad_done(current):
                completed_ids.add(identity)
                break
            if not _ad_candidate(current):
                errors.append("歌词卡看视频任务进度状态异常，停止继续上报")
                verified = False
                stop_all = True
                break
            previous = current["AchievedTimes"]
            if attempted:
                time.sleep(_AD_REPORT_INTERVAL)
            attempted += 1
            attempted_ids.add(identity)
            report_failed = False
            try:
                _call(client, _TASK_MODULE, "CgiTaskReport",
                      {"GroupKeyType": 1, "GroupKey": pool,
                       "ExtInfoStr": current["ExtInfoStr"]}, read=False)
            except CardTaskError as exc:
                errors.append(f"歌词卡看视频任务报告响应未确认，未重试：{exc}")
                report_failed = True
                stop_all = True
            now = None
            for read_index in range(len(_AD_PROGRESS_READ_DELAYS) + 1):
                if read_index:
                    time.sleep(_AD_PROGRESS_READ_DELAYS[read_index - 1])
                try:
                    rows = _tasks(client, pool)
                except CardTaskError:
                    errors.append("歌词卡看视频任务已尝试报告，服务器进度回读未确认")
                    verified = False
                    stop_all = True
                    break
                now = _matching(rows, identity)
                if (now is None or type(now.get("TaskType")) is not int
                        or now["TaskType"] != 2
                        or type(now.get("TotalTimes")) is not int
                        or now["TotalTimes"] != expected_total
                        or type(now.get("AchievedTimes")) is not int
                        or not previous <= now["AchievedTimes"] <= expected_total
                        or now.get("ExtInfoStr") != expected_proof):
                    errors.append("歌词卡看视频任务已尝试报告，同一任务进度尚未确认")
                    verified = False
                    stop_all = True
                    break
                if now["AchievedTimes"] > previous:
                    advanced += now["AchievedTimes"] - previous
                    break
            if not verified:
                break
            if _ad_done(now):
                completed_ids.add(identity)
                break
            if report_failed:
                break
            if now["AchievedTimes"] == previous:
                stop_reason = "延迟复查后服务端进度仍未增长，已停止继续上报，请稍后在官方任务页核对"
                stop_all = True
                break

    progress = []
    for row in rows:
        if (type(row.get("TaskType")) is int and row["TaskType"] == 2
                and type(row.get("AchievedTimes")) is int
                and type(row.get("TotalTimes")) is int):
            progress.append(f"{row['AchievedTimes']}/{row['TotalTimes']}")
    balance_after = None
    if attempted:
        try:
            balance_after = _home(client, pool)
        except CardTaskError:
            errors.append("歌词卡看视频任务已尝试报告，卡池次数回读未确认")
            verified = False
    pending = len(attempted_ids - completed_ids)
    if not attempted and not candidates:
        message = (f"歌词卡看视频任务无待处理项，当前进度 "
                   f"{'、'.join(progress) or '0/0'}")
    else:
        message = (f"歌词卡看视频任务尝试上报 {attempted} 次，服务器确认完成 "
                   f"{len(completed_ids)} 项、进度增加 {advanced} 次，"
                   f"当前进度 {'、'.join(progress) or '0/0'}")
    if stop_reason:
        message += "；" + stop_reason
    if errors:
        message += "；" + "；".join(errors)
    return {"ok": not errors and verified, "attempted": attempted,
            "done": len(completed_ids), "pending": pending, "advanced": advanced,
            "stop_reason": stop_reason,
            "errors": errors, "verified": verified, "changed": attempted > 0,
            "balance_before": before, "balance_after": balance_after,
            "msg": message}
