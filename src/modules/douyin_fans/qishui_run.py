"""Bounded, explicitly started daily music tasks using the existing safe jobs.

The run owns no credentials and never fabricates task progress.  A verified
native API/TASK session and comparable official counters are required before
any child job, and an uncertain child never turns into an automatic retry.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
import math
import os
from pathlib import Path
import re
import stat
import time

from . import qishui, qishui_actions, qishui_jobs, qishui_listening_jobs
from . import (qishui_client_player, qishui_listening_report, qishui_login,
               qishui_public_audio, qishui_share_action_jobs, qishui_share_jobs)

DEFAULT_COMMENT = "只愿菌心似我心，定不负相思意！"
PREFERRED_TRACK = "心字拼图"
_FORMAT = "qishui_run_v1"
_TZ = timezone(timedelta(hours=8))
_INPUTS = {"request_id", "text", "comment_track_id", "share_track_id", "listening_track_id"}
_FIELDS = ("request_id", "status", "stage", "message", "observed_date",
           "steps_completed", "comment_completed", "share_completed", "listening_seconds",
           "comment_total", "share_total", "listening_total", "active_listening_request_id",
           "task_complete", "created_at", "updated_at")
_TERMINAL = {"run_complete", "run_blocked", "run_unconfirmed", "run_stopped"}
_TASKS = {"comment": (11004, 4), "share": (11005, 2), "listening": (11003, 1200)}
_MAX_LISTEN_SEGMENTS = 240  # 1200 seconds / the child player's 5-second minimum.
_MAX_MEASURED_PLAYBACK_SECONDS = 1800
_LISTEN_SEGMENT_SECONDS = 60     # one progress write per real minute
# Official credit lags about one 60-second segment, and each 60-second interval
# costs ~64 seconds of wall time including its HTTP round trips.  A single
# segment of slack ran out while the last seconds were still settling (2026-12-24
# stopped at 1185/1200); four minutes leaves room for the final reports to land
# and be re-read before giving up.
_LISTEN_REPORT_SLACK = 240
_LISTEN_REPORT_LIMIT = 3600
_LABELS = {"comment": "评论", "share": "分享", "listening": "听歌"}
_UNITS = {"comment": "条", "share": "次", "listening": "秒"}


class _Blocked(ValueError):
    pass


class _Stopped(_Blocked):
    pass


def _now():
    return datetime.now(_TZ)


def validate_run_request(value):
    if not isinstance(value, dict) or set(value) != _INPUTS:
        raise ValueError("开始任务需要请求标识、评论和三项歌曲选择。")
    identifier = value.get("request_id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", identifier):
        raise ValueError("开始任务的请求标识无效。")
    qishui_actions.validate_comment("1", value.get("text"))
    for key in ("comment_track_id", "share_track_id", "listening_track_id"):
        if not isinstance(value.get(key), str) or (value[key] and not re.fullmatch(r"[1-9][0-9]{0,31}", value[key])):
            raise ValueError("歌曲选择无效；留空可使用目标歌手的实时默认歌曲。")
    return dict(value)


def _counts(listed):
    if not isinstance(listed, dict) or listed.get("ok") is not True or not qishui_jobs._fresh_task(listed):
        raise _Blocked("尚未读到今天有效的官方任务，请登录有效的汽水任务会话后重试。")
    rows = listed.get("tasks")
    if not isinstance(rows, list):
        raise _Blocked("官方任务列表尚未确认，未开始执行。")
    out = {}
    for name, (task_type, expected) in _TASKS.items():
        matches = [r for r in rows if isinstance(r, dict)
                   and type(r.get("api_task_type")) is int and r["api_task_type"] == task_type]
        progress = matches[0].get("progress") if len(matches) == 1 else None
        if not isinstance(progress, dict):
            raise _Blocked("评论、转发和听歌任务尚未得到唯一确认，未追加操作。")
        a, b = progress.get("completed_num"), progress.get("total_num")
        if (type(a) is not int or type(b) is not int or b != expected or not 0 <= a <= 86400
                or name != "listening" and a > b):
            raise _Blocked("官方任务数量与本次免费任务范围不一致，未追加操作。")
        out[name] = (a, b)
    return out


def _tracks(content, config, preferred):
    tracks = qishui_share_jobs._tracks(content, config)
    unique = {}
    for row in tracks:
        unique.setdefault(row["id"], row)
    tracks = list(unique.values())
    if not tracks:
        raise _Blocked("实时目录没有可确认的目标歌手歌曲，未开始执行。")
    if preferred and preferred not in unique:
        raise _Blocked("默认歌曲已不在本次目标歌手目录中，请重新选择后开始。")
    return sorted(tracks, key=lambda r: (r["id"] != preferred if preferred else r["name"] != PREFERRED_TRACK,
                                          r["name"] != PREFERRED_TRACK))


def _glob(root, pattern):
    # pathlib.glob suppresses some scandir errors. Traverse these fixed, shallow
    # patterns explicitly so an unreadable scope cannot hide a reservation.
    parts = pattern.split("/")
    if len(parts) not in (2, 3) or parts[0] != "*":
        raise _Blocked("历史执行记录的查找范围无效，已停止。")
    directories, found, inspected = [Path(root)], [], 0
    try:
        for level, component in enumerate(parts):
            next_directories = []
            for directory in directories:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        inspected += 1
                        if inspected > 5000:
                            raise _Blocked("历史执行记录过多，尚未完成防重核对，已停止。")
                        if not fnmatchcase(entry.name.casefold(), component.casefold()):
                            continue
                        info = entry.stat(follow_symlinks=False)
                        if (stat.S_ISLNK(info.st_mode)
                                or getattr(info, "st_file_attributes", 0) & 0x400):
                            raise _Blocked("历史执行记录包含链接或重解析目录，已停止防止漏检。")
                        if level == len(parts) - 1:
                            if not stat.S_ISREG(info.st_mode):
                                raise _Blocked("历史执行记录类型无法核对，已停止。")
                            found.append(Path(entry.path))
                        elif stat.S_ISDIR(info.st_mode):
                            next_directories.append(Path(entry.path))
            directories = next_directories
    except OSError:
        raise _Blocked("历史执行记录无法核对，已停止以避免重复操作。") from None
    return found


def _comment_used(root, track_id, text):
    fingerprint = qishui_jobs._digest([track_id, text])
    return bool(_glob(root, "*/reserved-" + fingerprint + ".json")
                or (Path(root) / "runs-v1" / ("comment-reserved-" + fingerprint + ".json")).exists())


def _share_record_blocks(record, today):
    if qishui_share_action_jobs._definitely_not_dispatched(record):
        return False
    observed = record.get("observed_date")
    try:
        previous_day = datetime.strptime(observed, "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError):
        return True
    # An acknowledged action from a previous day is finished. Unknown or
    # interrupted actions remain reserved, even when the account changes.
    return not (previous_day == observed and previous_day < today
                and record.get("format") == "qishui_share_action_job_v1"
                and record.get("operation") == "count_shared"
                and record.get("status") in {"share_action_accepted", "share_action_counter_increased"}
                and record.get("accepted") is True and record.get("ambiguous") is False)


def _share_used(root, track_id, today):
    """Keep uncertain intents, while allowing safe daily and preflight recovery."""
    records = {}
    try:
        for path in _glob(root, "*/share-action-v1/share-action-job-*.json"):
            record = qishui_jobs._read(path)
            if not isinstance(record, dict) or record.get("track_id") != track_id:
                continue
            if _share_record_blocks(record, today):
                return True
            identifier = record.get("request_id")
            if (isinstance(identifier, str)
                    and path.name == "share-action-job-" + qishui_jobs._digest(identifier) + ".json"
                    and record.get("scope") == path.parent.parent.name):
                records.setdefault(identifier, []).append(record)
        fingerprint = qishui_jobs._digest([track_id])
        for path in _glob(root, "*/share-reserved-*.json"):
            if path.name != "share-reserved-" + fingerprint + ".json" and not path.name.endswith("-" + fingerprint + ".json"):
                continue
            reservation = qishui_jobs._read(path)
            related = records.get(reservation.get("request_id"), []) if isinstance(reservation, dict) else []
            if isinstance(reservation, dict) and "scope" in reservation:
                if (reservation.get("format") != "qishui_run_share_reservation_v1"
                        or reservation.get("track_id") != track_id):
                    return True
                related = [record for record in related if record.get("scope") == reservation["scope"]]
            if len(related) != 1 or _share_record_blocks(related[0], today):
                return True
    except ValueError:
        raise _Blocked("原分享动作记录无法核对，请先更新原结果；未重复提交。") from None
    return False


def _reserve_share(root, track_id, today, request_id, scope):
    # The enclosing run lock serializes replacing a proven unsent reservation.
    # Legacy files remain intact, so an unresolved older intent is never lost.
    if _share_used(root, track_id, today):
        raise _Blocked("这首歌曲已有今日或未确认的分享记录，请先更新原结果。")
    path = Path(root) / "runs-v1" / ("share-reserved-" + today + "-"
                                    + qishui_jobs._digest([track_id]) + ".json")
    qishui_jobs._write(path, {"format": "qishui_run_share_reservation_v1",
                            "request_id": request_id, "observed_date": today,
                            "scope": scope, "track_id": track_id})


def _reserve(root, kind, fingerprint, request_id):
    try:
        qishui_jobs._write(Path(root) / "runs-v1" / (kind + "-reserved-" + fingerprint + ".json"),
                           {"request_id": request_id}, exclusive=True)
    except FileExistsError:
        raise _Blocked("相同内容已有执行意图，已阻止重复操作；请更新原结果。") from None


def _uncertain_listening(root, tracks, today):
    for path in _glob(root, "*/listening-v1/listening-job-*.json"):
        try:
            record = qishui_jobs._read(path)
        except ValueError:
            raise _Blocked("原听歌记录无法核对，请先更新原结果；未追加播放。") from None
        if not record or record.get("track_id") not in tracks:
            continue
        if record.get("observed_date") not in (None, today):
            continue
        active = record.get("status") in {"listening_preparing", "listening_playing", "listening_reporting"}
        unresolved = (record.get("ambiguous") is True or record.get("accepted") is True
                      and record.get("task_counter_increased") is not True and record.get("task_complete") is not True)
        if active or unresolved:
            raise _Blocked("有尚未确认结果的原听歌请求，请先更新原结果；未用新请求补播。")


def _listening_tracks(content, config):
    artist = config.get("qishui_artist_id")
    anchor = config.get("qishui_anchor_uid")
    return [{"id": row["id"], "duration_ms": row["duration_ms"],
             "artist_id": artist, "anchor_uid": anchor}
            for row in ((content or {}).get("tracks") or [])
            if isinstance(row, dict) and isinstance(row.get("duration_ms"), int)]


def _why(exc):
    """One readable line for a listening fallback that never sent anything."""
    if isinstance(exc, qishui_listening_report.ReportError):
        return str(exc.message or exc.reason)
    return str(exc) or exc.__class__.__name__


def _report_listening(config, content, observe, session, *, stop=None, on_update=None,
                      old_count=0):
    """Advance 11003 over plain HTTP when no playable media is available."""
    tracks = _listening_tracks(content, config)
    if not tracks:
        return {"ok": False, "reason": "实时目录没有可用于筛选用时的歌曲，未上报听歌时长。"}

    def counter():
        try:
            return observe(qishui_share_jobs._tasks(config, session))["listening"]
        except _Stopped:
            raise
        except Exception:
            return None

    target = _TASKS["listening"][1]
    remaining = max(0, target - (old_count if isinstance(old_count, int) else 0))
    mode = config.get("qishui_listening_source") or "report"
    try:
        if mode == "audio":
            # Real playback of the song's own public audio, then report it.
            played = qishui_public_audio.play_and_report(
                config, session, tracks, counter, target,
                stop=stop, on_update=on_update)
        else:
            played = qishui_listening_report.report_listening(
                config, session, tracks=tracks, counter=counter, target=target,
                stop=stop, on_update=on_update,
                # Reporting costs real seconds. Bound the loop by what is still
                # missing so an uncredited report can never spin for hours.
                max_seconds=min(remaining + _LISTEN_REPORT_SLACK, _LISTEN_REPORT_LIMIT),
                segment_seconds=_LISTEN_SEGMENT_SECONDS)
    except _Stopped:
        raise
    except Exception as exc:
        return {"ok": False, "reason": _why(exc)}
    if played.get("ok") is True:
        return {"ok": True, "reason": "官方听歌计数已通过真实时长上报推进。"}
    return {"ok": False, "reason": played.get("message") or "听歌上报未能推进官方计数。"}


def _client_listening(config, content, track_id, observe, session, *, stop=None, on_update=None):
    """Fall back to the client's own player when authorized media is stale.

    Capture-derived media is bound to the token it was recorded with, so a new
    session can never reuse it. The client still holds the native signature the
    media endpoints require, so it plays and reports instead.
    """
    artist = ((content or {}).get("artist") or {}).get("name") or ""
    if not isinstance(artist, str) or not artist.strip():
        return {"ok": False, "reason": "实时目录没有可确认的目标歌手，未启动客户端播放。"}

    def counter():
        try:
            return observe(qishui_share_jobs._tasks(config, session))["listening"]
        except _Stopped:
            raise
        except Exception:
            return None

    try:
        played = qishui_client_player.play_until(
            config.get("qishui_client_serial", ""), artist.strip(), track_id,
            counter, _TASKS["listening"][1], stop=stop, on_update=on_update)
    except _Stopped:
        raise
    except Exception as exc:
        return {"ok": False, "reason": _why(exc)}
    if played.get("ok") is True:
        return {"ok": True, "reason": "客户端播放已推进官方听歌计数。"}
    return {"ok": False, "reason": played.get("message") or "客户端播放未能推进官方计数。"}


def _wait(seconds, stop=None):
    """Interruptible pause so a queued stop is never hidden inside sleep()."""
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if callable(stop) and stop() is True:
            return True
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
    return bool(callable(stop) and stop() is True)


def _await_growth(config, session, observe, kind, old_count, *, stop=None, rounds=4,
                  delay=2.5):
    """Re-read the official counter before treating a receipt as lagged.

    The daily counter of a just-created comment is frequently one read behind
    the create receipt. Four short reads separate "lagging" from "not counted".
    """
    counts = None
    for attempt in range(rounds):
        if attempt and _wait(delay, stop):
            break
        try:
            counts = observe(qishui_share_jobs._tasks(config, session))
        except _Stopped:
            raise
        except Exception:
            counts = None
        if counts is not None and counts[kind][0] > old_count:
            return counts, True
    return counts, bool(counts is not None and counts[kind][0] > old_count)


def _bundle(record, latest):
    job = {k: record[k] for k in _FIELDS if k in record}
    return {**latest, "run_job": job, "result": {"status": record["status"],
            "verified": False, "message": record["message"], "run_job": job}}


def run(config, payload, *, journal_root, on_update=None, execution_allowed=None):
    """Own one process-wide journal lock, including across replaced sessions."""
    payload = validate_run_request(payload)
    try:
        with qishui_listening_jobs._process_lock(Path(journal_root) / "runs-v1"):
            return _run(config, payload, journal_root=journal_root, on_update=on_update,
                        execution_allowed=execution_allowed)
    except qishui_listening_jobs._Blocked:
        return _bundle({"request_id": payload["request_id"], "status": "run_blocked",
            "stage": "preflight", "task_complete": False, "active_listening_request_id": "",
            "message": "已有一键任务正在执行，请先停止或等待结果；未重复开始。"},
            {"content": {}, "listed": {}, "attempts": []})


def _run(config, payload, *, journal_root, on_update=None, execution_allowed=None):
    """Run only the remaining official 4/2/1200 tasks, never retry a send."""
    payload = validate_run_request(payload)
    root = Path(journal_root)
    signature = qishui_jobs._digest([payload, config.get("qishui_artist_id"),
        config.get("qishui_anchor_uid"), config.get("qishui_room_id") or "0"])
    path = root / "runs-v1" / ("run-" + qishui_jobs._digest(payload["request_id"]) + ".json")
    latest = {"content": {}, "listed": {}, "attempts": []}
    old = qishui_jobs._read(path)
    if old is not None:
        if (old.get("format") != _FORMAT or old.get("payload_hash") != signature
                or old.get("request_id") != payload["request_id"]):
            raise ValueError("相同开始请求不能替换任务内容或目标。")
        if old.get("status") not in _TERMINAL:
            old = {**old, "status": "run_unconfirmed", "active_listening_request_id": "",
                   "message": "此开始请求已有执行意图，未重新执行；请核对原任务结果。"}
        return _bundle(old, latest)
    timestamp = _now().isoformat(timespec="seconds")
    record = {"format": _FORMAT, "request_id": payload["request_id"], "payload_hash": signature,
              "status": "run_preflight", "stage": "preflight", "message": "正在核对登录、今日任务及默认歌曲。",
              "observed_date": None, "steps_completed": 0, "task_complete": False,
              "active_listening_request_id": "", "created_at": timestamp, "updated_at": timestamp}
    try:
        qishui_jobs._write(path, record, exclusive=True)
    except FileExistsError:
        return _bundle({**record, "status": "run_unconfirmed",
                        "message": "此开始请求已登记，未重复执行。"}, latest)

    def save():
        record["updated_at"] = _now().isoformat(timespec="seconds")
        qishui_jobs._write(path, record)
        if on_update is not None:
            try:
                on_update(_bundle(record, latest))
            except Exception:
                pass

    def permitted():
        return (config.get("qishui_execution_enabled") is True
                and qishui_jobs._execution_permitted(execution_allowed))

    def check():
        if not permitted():
            raise _Stopped("执行已停止或登录与目标发生变化，未追加任务。")
        if record["observed_date"] is not None and record["observed_date"] != _now().date().isoformat():
            raise _Stopped("日期已变化，本次任务已停止；未追加或补报操作。")

    def accept(bundle):
        for key in ("content", "listed", "comment_job", "share_action_job", "listening_job"):
            if bundle.get(key):
                latest[key] = bundle[key]
        latest["attempts"] = (latest["attempts"] + list(bundle.get("attempts") or []))[-500:]

    def observe(listed):
        counts = _counts(listed)
        if record["observed_date"] not in (None, listed["observed_date"]):
            raise _Stopped("官方任务日期已变化，未追加操作。")
        record["observed_date"] = listed["observed_date"]
        record.update(comment_completed=counts["comment"][0], comment_total=counts["comment"][1],
                      share_completed=counts["share"][0], share_total=counts["share"][1],
                      listening_seconds=counts["listening"][0], listening_total=counts["listening"][1])
        latest["listed"] = listed
        return counts

    issues = []
    lagged = []
    uncertain = False
    measured_playback = 0.0
    try:
        check()
        if config.get("provider") != "qishui":
            raise _Blocked("请保存汽水音乐模式后再开始免费任务。")
        session = qishui_share_jobs._session(config)
        checked = qishui_login._check(session, config)
        if not all(checked.get(k) is True for k in ("connected", "api_available", "tasks_available")):
            raise _Blocked("汽水 API 与今日任务登录尚未同时通过检查；请更新有效任务会话后再开始。")
        check()
        listed = qishui_share_jobs._tasks(config, session)
        counts = observe(listed)
        latest["attempts"].extend(listed.get("attempts") or [])
        if all(a >= b for a, b in counts.values()):
            record.update(status="run_complete", stage="complete", task_complete=True,
                          message="官方今日评论、转发和听歌任务均已完成，没有重复执行。")
            save()
            return _bundle(record, latest)
        content = qishui_share_jobs._content(config, session)
        latest["content"] = content
        latest["attempts"].extend(content.get("attempts") or [])
        ordered = {kind: _tracks(content, config, payload[kind + "_track_id"])
                   for kind in ("comment", "share", "listening")
                   if counts[kind][0] < counts[kind][1]}
        record.update(status="run_running", message="已核对今日任务，正在依次执行尚未完成的免费任务。")
        save()
        for kind in ("comment", "share", "listening"):
            check()
            record["stage"] = kind
            save()
            before = counts[kind][0]
            if before >= counts[kind][1]:
                continue
            try:
                if kind == "listening":
                    _uncertain_listening(root, {r["id"] for r in ordered[kind]}, record["observed_date"])
                budget = {"comment": 4, "share": 2, "listening": _MAX_LISTEN_SEGMENTS}[kind]
                for index in range(budget):
                    check()
                    # A fresh independent read also prevents a delayed prior
                    # completion from causing an unnecessary next action.
                    previous = counts[kind][0]
                    listed = qishui_share_jobs._tasks(config, session)
                    counts = observe(listed)
                    if counts[kind][0] < previous:
                        raise _Blocked("官方进度倒退，未追加操作；请更新原结果。")
                    if counts[kind][0] >= counts[kind][1]:
                        break
                    child_id = "run_" + qishui_jobs._digest([payload["request_id"], kind, index])[:48]
                    old_count = counts[kind][0]
                    reported_only = False
                    record["message"] = (f"正在执行{_LABELS[kind]}任务：官方 "
                                         f"{counts[kind][0]}/{counts[kind][1]}{_UNITS[kind]}。")
                    save()
                    if kind == "comment":
                        candidates = [r for r in ordered[kind] if not _comment_used(root, r["id"], payload["text"])]
                        if not candidates:
                            raise _Blocked("评论默认内容已用于这些歌曲，未重发历史评论；请修改内容或核对原结果。")
                        track = candidates[0]["id"]
                        _reserve(root, kind, qishui_jobs._digest([track, payload["text"]]), child_id)
                        child = qishui_jobs.execute_comment(config, {"request_id": child_id,
                            "track_id": track, "text": payload["text"]}, journal_root=root, execution_allowed=permitted)
                    elif kind == "share":
                        candidates = [row for row in ordered[kind]
                                      if not _share_used(root, row["id"], record["observed_date"])]
                        if not candidates:
                            raise _Blocked("这些歌曲已有今日或未确认的分享记录，未重复提交分享动作。")
                        track = candidates[0]["id"]
                        _reserve_share(root, track, record["observed_date"], child_id,
                                       qishui_jobs._scope(config))
                        child = qishui_share_action_jobs.execute_share_action(config,
                            {"request_id": child_id, "track_id": track}, journal_root=root,
                            execution_allowed=permitted)
                    else:
                        track = ordered[kind][index % len(ordered[kind])]["id"]
                        record["active_listening_request_id"] = child_id
                        record["message"] = ("正在准备一次静音听歌：先核对今日计数、授权素材与输出设备，"
                                             "不可用时改用真实时长上报。")
                        save()
                        def listening_update(value):
                            accept(value)
                            child_job = (value or {}).get("listening_job") if isinstance(value, dict) else None
                            if isinstance(child_job, dict) and isinstance(child_job.get("message"), str):
                                record["message"] = child_job["message"]
                            save()
                        child = qishui_listening_jobs.execute_listening(config,
                            {"request_id": child_id, "track_id": track}, journal_root=root,
                            on_update=listening_update, execution_allowed=permitted)
                        record["active_listening_request_id"] = ""
                        if (child.get("listening_job") or {}).get("status") == "listening_blocked":
                            # Bounded child jobs can be blocked before playback.
                            # Their long-running fallbacks must still honour a
                            # queued stop and publish progress, or the run looks
                            # stuck forever at the listening stage.
                            reported_only = True
                            stop_requested = lambda: not permitted()

                            def fallback_update(value):
                                # Publish the seconds each segment actually sent,
                                # so the page shows movement instead of a frozen
                                # "正在执行" line for the whole 20 minutes.
                                accept(value)
                                sent = value.get("reported_seconds") if isinstance(value, dict) else None
                                seen = value.get("completed") if isinstance(value, dict) else None
                                if type(sent) in (int, float):
                                    record["message"] = ("正在听歌上报：本次累计已报 "
                                        f"{int(sent)} 秒，官方 "
                                        f"{seen if seen is not None else '未读到'}"
                                        f"/{_TASKS['listening'][1]} 秒。可随时停止。")
                                save()

                            outcome = _report_listening(config, content, observe, session,
                                stop=stop_requested, on_update=fallback_update, old_count=old_count)
                            reasons = [] if outcome["ok"] else [str(outcome["reason"])]
                            if not outcome["ok"] and not stop_requested():
                                outcome = _client_listening(config, content, track, observe, session,
                                    stop=stop_requested, on_update=fallback_update)
                                if not outcome["ok"]:
                                    reasons.append(str(outcome["reason"]))
                            if stop_requested():
                                raise _Stopped("已请求停止，听歌兜底已安全中断；未确认的时长不补报。")
                            if not outcome["ok"]:
                                raise _Blocked("听歌没有送出可计入的时长："
                                               + "；".join(dict.fromkeys(reasons)))
                            listed = qishui_share_jobs._tasks(config, session)
                            counts = observe(listed)
                            child = {**child, "listed": listed, "listening_job": {
                                "request_id": child_id, "status": "listening_reported",
                                "accepted": True, "ambiguous": False,
                                "task_counter_increased": counts["listening"][0] > old_count,
                                "task_complete": counts["listening"][0] >= counts["listening"][1],
                                "counter_before": {"completed_num": old_count,
                                                   "total_num": counts["listening"][1]},
                                "counter_after": {"completed_num": counts["listening"][0],
                                                  "total_num": counts["listening"][1]},
                                "counter_comparable": True, "message": outcome["reason"]}}
                    accept(child)
                    record["steps_completed"] += 1
                    job = child.get({"comment": "comment_job", "share": "share_action_job",
                                     "listening": "listening_job"}[kind]) or {}
                    if (kind == "share" and job.get("status") == "share_action_blocked"
                            and job.get("accepted") is False and job.get("ambiguous") is False):
                        raise _Blocked("本次分享未提交：" + str(job.get("message") or "预检未通过。")
                                       + "可再次开始，重新核对今日剩余任务。")
                    if job.get("ambiguous") is True:
                        uncertain = True
                    try:
                        counts = observe(child.get("listed") or {})
                    except _Blocked:
                        uncertain = True
                        raise _Blocked("本项原回执已保留，但官方同日进度未能确认；未追加该项。") from None
                    save()
                    check()
                    if counts[kind][0] >= counts[kind][1]:
                        break
                    if job.get("ambiguous") is True or job.get("accepted") is not True:
                        uncertain = True
                        raise _Blocked("本项操作结果尚未确认，已停止追加该项；请更新原结果。")
                    if counts[kind][0] <= old_count:
                        # The daily counter of a just-created action is often one
                        # read behind its own receipt; give it a bounded moment
                        # before deciding the action was not credited.
                        counts, grew = _await_growth(config, session, observe, kind, old_count,
                                                     stop=lambda: not permitted())
                        if counts is None:
                            raise _Blocked("官方同日进度无法读取，未追加该项；请更新原结果。")
                        if not grew:
                            if kind == "listening" or job.get("counter_comparable") is not True:
                                uncertain = True
                                raise _Blocked("本项操作结果或同日进度增长尚未确认，已停止追加该项；请更新原结果。")
                            # A confirmed receipt is enough to continue: the same
                            # song+content can never be submitted twice, so the
                            # remaining distinct songs are all that is left.
                            lagged.append(_LABELS[kind])
                            record["message"] = (f"官方{_LABELS[kind]}计数尚未跟上，已确认的回执不会重发；"
                                                 "继续处理剩余歌曲。")
                            save()
                    if kind == "listening" and not reported_only:
                        measured = job.get("measured_seconds")
                        if (job.get("audio_muted") is not True or type(measured) not in (int, float)
                                or not math.isfinite(measured) or not 0 < measured <= 600):
                            uncertain = True
                            raise _Blocked("本次静音实听时长未能核对，未追加播放。")
                        measured_playback += measured
                        if measured_playback >= _MAX_MEASURED_PLAYBACK_SECONDS:
                            raise _Blocked("本次真实静音播放已达到有界时长，未继续追补；请核对官方进度。")
                if counts[kind][0] < counts[kind][1]:
                    issues.append("已达到本次有界执行次数，该项尚未达到官方目标。")
            except _Stopped:
                raise
            except _Blocked as exc:
                issues.append(str(exc))
            except (ValueError, OSError) as exc:
                # These messages are already written for the operator; keeping
                # them makes a silent "did nothing" stage explain itself.
                issues.append("本项登录、目录或执行记录未能核对，已停止追加该项：" + str(exc))
            record["active_listening_request_id"] = ""
            save()
        check()
        final = qishui_share_jobs._tasks(config, session)
        counts = observe(final)
        complete = all(a >= b for a, b in counts.values())
        lag_note = ("官方" + "、".join(dict.fromkeys(lagged))
                    + "计数仍有延迟，已按确认回执继续处理剩余项目。") if lagged else ""
        record.update(task_complete=complete, status="run_complete" if complete else
                      "run_unconfirmed" if uncertain else "run_blocked", stage="complete" if complete else "pending",
                      message=(("官方今日评论、转发和听歌任务均已达到目标。")
                               if complete else
                               ("本次执行已结束，仍有未完成项目。" + " ".join(dict.fromkeys(issues))))
                              + lag_note)
    except _Stopped as exc:
        record.update(status="run_stopped", message=str(exc) + (
            " 停止前已发现：" + " ".join(dict.fromkeys(issues)) if issues else ""))
    except _Blocked as exc:
        record.update(status="run_blocked", message=str(exc))
    except Exception:
        record.update(status="run_unconfirmed", message="本次任务结果未能安全确认，已停止；原操作不会自动重发。")
    record["active_listening_request_id"] = ""
    try:
        save()
    except OSError:
        record.update(status="run_unconfirmed", task_complete=False,
                      message="任务结果未能保存，请核对原记录；未重新执行。")
    return _bundle(record, latest)
