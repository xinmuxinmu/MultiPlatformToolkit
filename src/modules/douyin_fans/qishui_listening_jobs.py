"""One measured, forcibly muted playback with independent official verification.

The caller supplies a song, never a duration. Captured playback sessions are not
replayed. Interrupted/ambiguous jobs can only be inspected, not resumed or sent
again. Media, credentials and telemetry contexts stay out of the journal.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import re
import threading
import uuid

from . import qishui, qishui_actions, qishui_jobs

_TZ = timezone(timedelta(hours=8))
_FORMAT = "qishui_listening_job_v1"
_ACTIVE = {"listening_preparing", "listening_playing", "listening_reporting"}
_FIELDS = ("request_id", "status", "audio_muted", "elapsed_seconds", "rendered_seconds",
           "media_source", "is_preview", "authorized_seconds",
           "measured_seconds", "accepted", "ambiguous", "task_counter_increased",
           "task_complete", "counter_before", "counter_after", "observed_date",
           "verification_observed_date", "counter_comparable",
           "message", "created_at", "updated_at")
_LOCK = threading.RLock()
_RUNNING = {}
_MEDIA_FAILURES = {
    "listening_capture_unavailable": "听歌抓包无法读取，未准备音频或开始播放。",
    "listening_media_context_invalid": "听歌授权素材与当前汽水会话或目标不匹配，未播放。",
    "listening_media_target_unverified": "未能实时确认所选歌曲属于目标歌手，未播放。",
    "authorized_media_unavailable": "未找到所选歌曲当前有效的授权素材；旧素材可能已过期或不适用，未播放或上报。",
    "authorized_media_download_failed": "当前授权音频未能下载，未播放或上报。",
    "listening_decoder_unavailable": "当前环境缺少音频解码支持，未播放或上报。",
    "matching_log_session_unavailable": "抓包里的日志会话与当前登录态不是同一个令牌，未用抓包上下文播放。",
    "listening_log_context_invalid": "抓包的日志上下文不可用，未用抓包上下文播放。",
    "authorized_media_decode_failed": "授权音频未能解码，未播放或上报。",
    "authorized_media_decode_unconfirmed": "音频解码结果与授权时长不符，未播放或上报。",
    "public_preview_unavailable": "未能确认所选歌曲的实时官方试听授权，未播放或上报。",
    "public_preview_download_failed": "官方试听音频未能下载，未播放或上报。",
    "public_preview_decode_failed": "官方试听音频未能解码，未播放或上报。",
    "public_preview_decode_unconfirmed": "官方试听范围与音频文件不符，未播放或上报。",
    "public_preview_decoder_unavailable": "当前环境缺少试听音频解码支持，未播放或上报。",
}


class _Blocked(ValueError):
    pass


def _now():
    return datetime.now(_TZ)


def validate_listening_request(value, *, recheck=False):
    fields = {"request_id"} if recheck else {"request_id", "track_id"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("听歌需要请求标识和明确所选歌曲；停止或复查只需要请求标识。")
    identifier = value.get("request_id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", identifier):
        raise ValueError("听歌请求标识无效。")
    result = {"request_id": identifier}
    if not recheck:
        track = value.get("track_id")
        if not isinstance(track, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", track):
            raise ValueError("请选择目标歌手的有效歌曲。")
        result["track_id"] = track
    return result


def _scope(config):
    if not re.fullmatch(r"[a-f0-9]{64}", str(config.get("_session_scope") or "")):
        raise ValueError("请先固定本机汽水会话。")
    for name in ("qishui_artist_id", "qishui_anchor_uid"):
        if not isinstance(config.get(name), str) or not re.fullmatch(r"[1-9][0-9]{0,31}", config[name]):
            raise ValueError("请先配置目标歌手和粉丝团。")
    return qishui_jobs._scope(config)


def _session(config):
    value = qishui.load_session(config.get("qishui_session_file", ""),
                                expected_scope=config["_session_scope"])
    if value.get("scope") != config["_session_scope"] or any(
            host not in value.get("services", {}) for host in (qishui.API_HOST, qishui.TASK_HOST)):
        raise _Blocked("汽水会话已变化或缺少独立任务会话，未启动播放。")
    return value


def _progress(value):
    if not isinstance(value, dict):
        return None
    a, b = value.get("completed_num"), value.get("total_num")
    # The live service legitimately reports 1224/1200; do not discard an
    # overshoot as missing progress or start another playback after completion.
    if type(a) is int and type(b) is int and 0 <= a <= 86400 and b == 1200:
        return {"completed_num": a, "total_num": b}
    return None


def _counter(listed):
    if not isinstance(listed, dict) or listed.get("ok") is not True:
        return None
    rows = listed.get("tasks")
    if not isinstance(rows, list):
        return None
    rows = [r for r in rows if isinstance(r, dict)
            and type(r.get("api_task_type")) is int and r["api_task_type"] == 11003]
    return _progress(rows[0].get("progress")) if len(rows) == 1 else None


def _fresh(listed):
    if not isinstance(listed, dict):
        return False
    timestamp = qishui_jobs._observed_time(listed.get("observed_at"))
    now = _now()
    return (timestamp is not None and listed.get("observed_date") == now.date().isoformat()
            and timestamp.astimezone(_TZ).date() == now.date()
            and abs((now - timestamp).total_seconds()) <= 300)


def _tasks(config, session):
    return qishui_jobs._fetch_tasks(config, session["services"][qishui.TASK_HOST])


def _bundle(record, *, content=None, listed=None, attempts=()):
    public = {k: record[k] for k in _FIELDS if k in record}
    return {"result": {"status": record["status"], "verified": False,
                       "message": record["message"], "listening_job": public},
            "listening_job": public, "content": content or {}, "listed": listed or {},
            "attempts": list(attempts)}


def _verify(record, config, session):
    try:
        listed = _tasks(config, session)
    except Exception:
        listed = {}
    listed = listed if isinstance(listed, dict) else {}
    before, after = _progress(record.get("counter_before")), _counter(listed)
    first = qishui_jobs._observed_time(record.get("baseline_observed_at"))
    last = qishui_jobs._observed_time(listed.get("observed_at"))
    comparable = (before is not None and after is not None and _fresh(listed)
                  and record.get("observed_date") == listed.get("observed_date")
                  and first is not None and last is not None and last >= first
                  and before["total_num"] == after["total_num"])
    record.update(counter_after=after if comparable else None,
                  task_counter_increased=after["completed_num"] > before["completed_num"] if comparable else None,
                  task_complete=after["completed_num"] >= after["total_num"] if comparable else None)
    if record.get("task_complete"):
        record.update(status="listening_complete", message="官方今日听歌任务已达到 1200/1200 秒。")
    elif record.get("task_counter_increased"):
        record.update(status="listening_counter_increased",
                      message="官方今日听歌累计秒数已增加；尚未完成 1200 秒，可继续只读复查。")
    elif record.get("accepted"):
        record.update(status="listening_accepted",
                      message="本次真实静音播放的日志回执已确认；官方计入可能延迟，请只读复查。")
    elif record.get("ambiguous"):
        record.update(status="listening_ambiguous",
                      message="本次播放上报结果不明确，禁止补报或重播此请求；可只读复查官方任务。")
    elif not comparable:
        record["message"] = "原听歌记录保留；本次未取得可比较的任务计数，没有再次播放或上报。"
    comparison_note = qishui_jobs._comparison_note(record, listed, comparable)
    if comparison_note:
        record["message"] = "原听歌记录保留；本次读取的任务日期已变化，没有再次播放或上报。"
    record["message"] += comparison_note
    record["updated_at"] = _now().isoformat(timespec="seconds")
    return listed


@contextmanager
def _process_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "active.lock").open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0"); stream.flush()
        stream.seek(0)
        acquired = False
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError:
            raise _Blocked("此会话已有静音播放执行中，请先停止或等待结束。") from None
        try:
            yield
        finally:
            if acquired:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def request_stop(payload):
    """Cancel immediately, independently of the normal worker's busy queue."""
    identifier = validate_listening_request(payload, recheck=True)["request_id"]
    with _LOCK:
        running = _RUNNING.get(identifier)
        if running is not None:
            running["cancel"].set()
            handle = running.get("handle")
        else:
            handle = None
    if handle is not None:
        handle.stop()
    return {"ok": True, "stopping": running is not None, "request_id": identifier,
            "message": "已请求停止静音播放；未确认完成的片段不会补报时长。" if running is not None else
                       "此请求没有正在运行的播放器；可只读复查原记录。"}


def stop_for_config(config):
    """Revoke this connection's active playback without waiting on its worker."""
    scope = _scope(config)
    handles = []
    stopped = 0
    with _LOCK:
        for running in _RUNNING.values():
            if running.get("scope") != scope:
                continue
            running["cancel"].set()
            stopped += 1
            if running.get("handle") is not None:
                handles.append(running["handle"])
    for handle in handles:
        try:
            handle.stop()
        except Exception:
            # Cancellation still reaches handle.wait; never undo revocation.
            pass
    return {"stopped": stopped}


def _measured(result, duration):
    if not isinstance(result, dict) or result.get("complete") is not True:
        return None
    if result.get("muted") is not True or result.get("volume") != 0.0:
        return None
    values = [result.get(k) for k in ("started_at", "ended_at", "elapsed_seconds", "rendered_seconds")]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        return None
    start, end, elapsed, rendered = values
    if start <= 0 or end < start or elapsed < duration - .5 or rendered < duration - .2:
        return None
    measured = min(elapsed, rendered, end - start, duration)
    return measured if 0 < measured <= 600 else None


def execute_listening(config, payload, *, journal_root, recheck=False, on_update=None,
                      execution_allowed=None):
    """Play one explicitly selected song once; rechecks never play or send."""
    payload = validate_listening_request(payload, recheck=recheck)
    scope = _scope(config)
    directory = Path(journal_root) / scope / "listening-v1"
    path = directory / ("listening-job-" + qishui_jobs._digest(payload["request_id"]) + ".json")
    record = qishui_jobs._read(path)
    if record is not None:
        if (record.get("format") != _FORMAT or record.get("scope") != scope
                or record.get("request_id") != payload["request_id"]):
            raise ValueError("听歌记录与当前会话或目标不匹配。")
        if not recheck:
            if record.get("track_id") != payload["track_id"]:
                raise ValueError("相同听歌请求标识不能更换歌曲。")
            return _bundle(record)
        original = dict(record)
        listed = _verify(record, config, _session(config))
        if original.get("status") not in _ACTIVE:
            qishui_jobs._write(path, record)
        return _bundle(record, listed=listed, attempts=listed.get("attempts") or [])
    if recheck:
        raise ValueError("当前会话和目标下没有此听歌记录，未播放或上报。")
    timestamp = _now().isoformat(timespec="seconds")
    record = {"format": _FORMAT, "scope": scope, "request_id": payload["request_id"],
              "track_id": payload["track_id"], "status": "listening_preparing",
              "audio_muted": False, "accepted": False, "ambiguous": False,
              "task_counter_increased": None, "task_complete": None,
              "counter_before": None, "counter_after": None,
              "created_at": timestamp, "updated_at": timestamp,
              "message": "静音播放意图已保存，正在核对今日任务、授权素材与真实输出设备。"}
    try:
        qishui_jobs._write(path, record, exclusive=True)
    except FileExistsError:
        return _bundle({**record, "message": "此请求已登记，请只读复查；没有再次播放。"})
    content, listed, attempts = {}, {}, []
    handle = None
    running = {"scope": scope, "cancel": threading.Event(), "handle": None}
    registered = False

    def save():
        record["updated_at"] = _now().isoformat(timespec="seconds")
        qishui_jobs._write(path, record)
        if on_update is not None:
            try:
                on_update(_bundle(record, content=content, listed=listed, attempts=attempts))
            except OSError:
                pass

    def not_cancelled():
        if not qishui_jobs._execution_permitted(execution_allowed):
            running["cancel"].set()
        if running["cancel"].is_set():
            raise _Blocked("用户已停止或执行开关已关闭；未完成的片段不会补报时长。")

    try:
        with _LOCK:
            if payload["request_id"] in _RUNNING or any(r["scope"] == scope for r in _RUNNING.values()):
                raise _Blocked("此会话已有静音播放执行中，请先等待或停止。")
            _RUNNING[payload["request_id"]] = running
            registered = True
        with _process_lock(directory):
            from . import qishui_listening_audio as audio
            from . import qishui_listening_media as media
            from . import qishui_listening_telemetry as telemetry

            not_cancelled()
            session = _session(config)
            service = session["services"][qishui.API_HOST]
            listed = _tasks(config, session)
            attempts.extend(listed.get("attempts") or [])
            before = _counter(listed)
            if before is None or not _fresh(listed):
                raise _Blocked("尚未读到今天唯一有效的 11003 听歌计数，未播放。")
            record.update(counter_before=before, counter_after=before,
                          observed_date=listed["observed_date"], baseline_observed_at=listed["observed_at"])
            if before["completed_num"] >= before["total_num"]:
                record.update(status="listening_not_needed", task_complete=True,
                              message="官方今日听歌任务已经完成，没有重复播放或上报。")
                save()
                return _bundle(record, listed=listed, attempts=attempts)
            not_cancelled()
            context = telemetry.load_context(config.get("qishui_capture_file", ""), service)
            prepared = media.prepare_media(config.get("qishui_capture_file", ""), service,
                config["qishui_artist_id"], payload["track_id"], anchor_uid=config["qishui_anchor_uid"],
                allow_public_preview=True)
            duration = prepared.get("duration_seconds")
            if type(duration) not in (int, float) or not math.isfinite(duration) or not 5 <= duration <= 600:
                raise _Blocked("授权音频时长无法确认，未播放。")
            source = prepared.get("source", "authorized_capture")
            if (source not in {"authorized_capture", "official_public_preview"}
                    or type(prepared.get("is_preview")) is not bool
                    or source == "official_public_preview" and (prepared["is_preview"] is not True or duration > 90)):
                raise _Blocked("授权音频来源或试听范围无法确认，未播放。")
            record.update(media_source=source, is_preview=prepared["is_preview"],
                          authorized_seconds=round(duration, 3))
            not_cancelled()
            _session(config)
            if not _fresh(listed):
                raise _Blocked("播放前任务观测已过期，请重新读取后选择歌曲。")
            save()
            not_cancelled()
            handle = audio.start_playback(prepared["pcm"], expected_seconds=duration)
            with _LOCK:
                running["handle"] = handle
            not_cancelled()
            started = handle.wait_started(timeout=12)
            started_at = started.get("started_at")
            if type(started_at) not in (int, float) or not math.isfinite(started_at) or started_at <= 0:
                raise _Blocked("未能确认静音设备开始播放，未上报。")
            record.update(status="listening_playing", audio_muted=True,
                          message=("已核验进程静音和音量 0，正在实际播放官方试听片段；仅记录实际试听时长，可随时停止。"
                                   if source == "official_public_preview" else
                                   "已核验进程静音和音量 0，正在实际播放所选歌曲；可随时停止。"))
            save()
            not_cancelled()
            action = {"need_report_feed": False, "is_from_cache": False, "queue_type": "chart",
                      "sub_queue_type": "", "feed_related_items": [], "action_type": "play",
                      "scene_name": "fansclub_page", "is_listen_video": False, "ai_recommend_id": "",
                      "feed_request_id": "", "sub_scene_name": "", "item_type": "track",
                      "item_id": payload["track_id"], "is_collected": False}
            record["start_dispatching"] = True
            save()
            not_cancelled()
            qishui_actions._request("POST", "/luna/action", service, body={"actions": [action]})
            not_cancelled()
            sid = str(uuid.uuid4())
            common = dict(track_id=payload["track_id"], artist_id=config["qishui_artist_id"],
                          anchor_uid=config["qishui_anchor_uid"], session_id=sid, started_at=started_at,
                          duration_ms=prepared["duration_ms"], is_preview=prepared["is_preview"])
            not_cancelled()
            record["start_receipt"] = telemetry.send_start(context, **common)
            save()
            if (record["start_receipt"].get("accepted") is not True
                    or record["start_receipt"].get("user_is_auth") != 1
                    or record["start_receipt"].get("user_is_login") != 1):
                raise _Blocked("当前日志认证或开始回执未确认，已停止；未上报完成时长。")
            result = handle.wait(cancel_event=running["cancel"], timeout=duration + 15)
            not_cancelled()
            measured = _measured(result, duration)
            if measured is None or abs(result["started_at"] - started_at) > .1:
                record.update(status="listening_unconfirmed", message="设备渲染和真实用时未共同确认完整播放，未补报完成时长。")
                save()
                return _bundle(record, listed=listed, attempts=attempts)
            record.update(elapsed_seconds=round(result["elapsed_seconds"], 3),
                          rendered_seconds=round(result["rendered_seconds"], 3),
                          measured_seconds=math.floor(measured * 1000) / 1000)
            _session(config)
            if _now().date().isoformat() != record["observed_date"]:
                raise _Blocked("播放跨越服务日期，已停止上报；请独立复查任务。")
            not_cancelled()
            record.update(status="listening_reporting", finish_dispatching=True, ambiguous=True,
                          message="真实静音播放已完成，只提交本次测得的时长；不确定结果不会重发。")
            save()
            not_cancelled()
            receipt = telemetry.send_finish(context, **common, ended_at=result["ended_at"],
                                            measured_seconds=record["measured_seconds"])
            record["finish_receipt"] = receipt
            record["accepted"] = (receipt.get("accepted") is True and receipt.get("user_is_auth") == 1
                                  and receipt.get("user_is_login") == 1)
            record["ambiguous"] = not record["accepted"]
            record["status"] = "listening_accepted" if record["accepted"] else "listening_ambiguous"
            save()
            listed = _verify(record, config, _session(config))
            attempts.extend(listed.get("attempts") or [])
            save()
    except Exception as exc:
        cancelled = running["cancel"].is_set()
        dispatched = record.get("finish_dispatching") is True
        record.update(status="listening_cancelled" if cancelled else
                      "listening_ambiguous" if dispatched else "listening_blocked",
                      ambiguous=dispatched and not record.get("accepted", False),
                      message=("已停止静音播放；未完成的片段不会补报，已发送的回执仅供只读复查。" if cancelled else
                               str(exc) if isinstance(exc, _Blocked) else
                               _MEDIA_FAILURES[str(exc)] if isinstance(exc, ValueError) and str(exc) in _MEDIA_FAILURES else
                               "听歌执行未能安全完成，已停止；未确认的时长不补报，已有请求不自动重发。"))
        try:
            save()
        except OSError:
            pass
    finally:
        if handle is not None:
            try:
                handle.stop()
            except Exception:
                pass
        if registered:
            with _LOCK:
                if _RUNNING.get(payload["request_id"]) is running:
                    _RUNNING.pop(payload["request_id"], None)
    return _bundle(record, content=content, listed=listed, attempts=attempts)
