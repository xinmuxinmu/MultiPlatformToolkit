"""Durable, one-shot Qishui comments with independent read-only verification.

Only explicit text and a freshly verified artist track may be submitted.
Neither a replayed capture nor a successful POST proves fan-task credit.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

from . import fans_tasks, qishui, qishui_actions

_SHANGHAI = timezone(timedelta(hours=8))
_PUBLIC_FIELDS = ("request_id", "status", "accepted", "ambiguous", "visible",
                  "task_counter_increased", "task_complete", "counter_before",
                  "counter_after", "observed_date", "verification_observed_date", "counter_comparable",
                  "message", "created_at", "updated_at")


def validate_comment_request(value, *, recheck=False):
    if not isinstance(value, dict):
        raise ValueError("评论操作需要 JSON 对象。")
    allowed = {"request_id"} if recheck else {"request_id", "track_id", "text"}
    if set(value) != allowed:
        raise ValueError("请提供请求标识、曲目和明确评论内容；复查只需要请求标识。")
    identifier = value.get("request_id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", identifier):
        raise ValueError("评论请求标识无效。")
    result = {"request_id": identifier}
    if not recheck:
        track_id, text = value.get("track_id"), value.get("text")
        if not isinstance(track_id, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", track_id):
            raise ValueError("请选择目标歌手的有效曲目。")
        qishui_actions.validate_comment(track_id, text)
        result.update(track_id=track_id, text=text)
    return result


def _now():
    return datetime.now(_SHANGHAI)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _scope(config):
    return _digest([config.get("_session_scope"), config.get("qishui_artist_id"),
                    config.get("qishui_anchor_uid"), config.get("qishui_room_id") or "0"])


def _execution_permitted(callback):
    """The owning backend may revoke a queued operation during preflight."""
    if callback is None:
        return True
    try:
        return callback() is True
    except Exception:
        return False


def _read(path):
    try:
        with path.open("r", encoding="utf-8") as stream:
            raw = stream.read(65537)
        value = json.loads(raw) if len(raw) <= 65536 else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise ValueError("评论执行记录无法核对；为避免重复提交，已停止。") from None
    if not isinstance(value, dict):
        raise ValueError("评论执行记录格式无效，未再次提交。")
    return value


def _write(path, value, *, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False, indent=2)
    if exclusive:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        return
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows can briefly deny replacement while another local reader or
        # scanner holds the file. Retry this same atomic disk update only;
        # callers must never repeat a comment/share HTTP request.
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 3:
                    raise
                time.sleep((0.02, 0.05, 0.1)[attempt])
    finally:
        temporary.unlink(missing_ok=True)


def _public(record):
    return {key: record[key] for key in _PUBLIC_FIELDS if key in record}


def _out(record, *, content=None, listed=None, attempts=()):
    job = _public(record)
    return {"result": {"status": record["status"], "verified": False,
                       "message": record["message"], "comment_job": job},
            "comment_job": job, "content": content or {}, "listed": listed or {},
            "attempts": list(attempts)}


def _fetch_tasks(config, service):
    return fans_tasks.fetch_tasks(
        {"artist_id": config["qishui_artist_id"], "anchor_uid": config["qishui_anchor_uid"],
         "room_id": config.get("qishui_room_id") or "0"}, app_context="qishui",
        headers=service["headers"], cookies=service["cookies"], common_params=service["common_params"])


def _counter(listed):
    if not listed.get("ok"):
        return None
    rows = [t for t in listed.get("tasks", []) if t.get("api_task_type") == 11004]
    if len(rows) != 1:
        return None
    value = rows[0].get("progress") or {}
    completed, total = value.get("completed_num"), value.get("total_num")
    if type(completed) is not int or type(total) is not int or not 0 <= completed <= total or total <= 0:
        return None
    return {"completed_num": completed, "total_num": total}


def _observed_time(value):
    try:
        observed = datetime.fromisoformat(value)
        return observed if observed.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def _fresh_task(listed):
    observed = _observed_time(listed.get("observed_at"))
    return (listed.get("observed_date") == _now().date().isoformat() and observed is not None
            and observed.astimezone(_SHANGHAI).date().isoformat() == listed.get("observed_date")
            and abs((_now() - observed).total_seconds()) <= 300)


def _task_date(value):
    """A task date is explicit server evidence, never a local update time."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _comment_record_day(record, today):
    """Return '' for proven unsent, the verified receipt day, or None if uncertain."""
    if record.get("ambiguous") is not False:
        return None
    day = _task_date(record.get("observed_date"))
    if record.get("observed_date") is not None and (not day or day > today):
        return None
    if (record.get("status") in ("comment_blocked", "comment_not_needed")
            and record.get("accepted") is False and record.get("receipt_id") is None):
        return ""
    receipt = record.get("receipt_id")
    if (day and record.get("accepted") is True
            and record.get("status") in ("comment_accepted", "comment_counter_increased")
            and isinstance(receipt, str) and re.fullmatch(r"[1-9][0-9]{0,31}", receipt)):
        return day
    return None


def _run_comment_claim(root, day, scope, request_id, track_id, fingerprint):
    path = Path(root) / "runs-v1" / f"comment-reserved-{day}-{fingerprint}.json"
    return path, {"format": "qishui_run_comment_reservation_v1", "scope": scope,
                  "request_id": request_id, "observed_date": day, "track_id": track_id}


def _reserve_comment(directory, record, run_date):
    """Manual submissions stay one-shot. Daily runs also hold a dated global claim."""
    fingerprint = record["payload_hash"]
    if run_date is not None:
        claim_path, claim = _run_comment_claim(directory.parent, run_date, record["scope"],
                                              record["request_id"], record["track_id"], fingerprint)
        if _read(claim_path) != claim:
            raise ValueError("本次评论与今日一键任务记录不匹配，未提交评论。")

    # Keep the first scope reservation intact, including legacy records. A
    # manual submission racing selection must win or lose this exclusive create.
    path = directory / ("reserved-" + fingerprint + ".json")
    try:
        _write(path, {"request_id": record["request_id"]}, exclusive=True)
        return
    except FileExistsError:
        pass
    if run_date is not None:
        owner = (_read(path) or {}).get("request_id")
        if isinstance(owner, str) and re.fullmatch(r"[A-Za-z0-9_-]{16,80}", owner):
            previous = _read(directory / ("job-" + _digest(owner) + ".json"))
            if (previous and previous.get("request_id") == owner
                    and all(previous.get(k) == record[k] for k in ("scope", "track_id", "payload_hash"))):
                prior_day = _comment_record_day(previous, run_date)
                if prior_day is not None and prior_day < run_date:
                    return
    raise ValueError("同一曲目和内容已有执行记录，已阻止重复发送，请复查原请求。")


def public_job_dates(record, *, today):
    """Project date labels without modifying receipts or durable intent."""
    result = dict(record)
    task_date = _task_date(record.get("observed_date"))
    result.update(task_date_known=task_date is not None,
                  task_date_is_today=task_date == today, historical=task_date != today)
    return result


def _comparison_note(record, listed, comparable):
    """Expose why a readback cannot credit a different day's action."""
    original = _task_date(record.get("observed_date"))
    current = _task_date(listed.get("observed_date"))
    record.update(verification_observed_date=current, counter_comparable=bool(comparable))
    if original is not None and current is not None and original != current:
        return (f" 原动作任务日为 {original}，本次读取为 {current}；未作跨日计数比较。"
                "只读复查不会重新提交。")
    return ""


def _verify(record, config, session):
    """No POST here. Missing first-page visibility never proves rejection."""
    attempts = []
    record["visible"] = None
    if record.get("receipt_id"):
        try:
            readback = qishui_actions.readback_comment(
                track_id=record["track_id"], receipt_id=record["receipt_id"],
                service=session["services"][qishui.API_HOST])
            attempts.extend(readback.get("attempts") or [])
            if readback.get("visible") is True:
                record["visible"] = True
        except Exception:
            # The durable receipt survives a failed read; never retry create.
            pass
    try:
        listed = _fetch_tasks(config, session["services"][qishui.TASK_HOST])
        attempts.extend(listed.get("attempts") or [])
    except Exception:
        listed = {}
    after = _counter(listed)
    before_time = _observed_time(record.get("baseline_observed_at"))
    after_time = _observed_time(listed.get("observed_at"))
    comparable = (after is not None and record.get("counter_before") is not None
                  and listed.get("observed_date") == record.get("observed_date")
                  and _fresh_task(listed) and before_time is not None and after_time >= before_time
                  and after["total_num"] == record["counter_before"]["total_num"])
    if comparable:
        record["counter_after"] = after
        record["task_counter_increased"] = after["completed_num"] > record["counter_before"]["completed_num"]
        record["task_complete"] = after["completed_num"] >= after["total_num"]
    else:
        record.update(counter_after=None, task_counter_increased=None, task_complete=None)
    comparison_note = _comparison_note(record, listed, comparable)
    if record.get("accepted"):
        record["status"] = "comment_counter_increased" if record.get("task_counter_increased") else "comment_accepted"
        record["message"] = ("评论接口已返回创建回执；配置的任务会话计数已增加。"
                             if record.get("task_counter_increased") else
                             "评论接口已返回创建回执；尚未确认同日评论任务计数增加，可只读复查。")
    elif record.get("ambiguous"):
        record["status"] = "comment_ambiguous"
        record["message"] = "评论请求结果不明确，已阻止重发；请只读复查并在官方端核对。"
    else:
        record["message"] = "本请求没有确认评论创建成功；本次仅复查，未重发。"
    if comparison_note and record.get("accepted"):
        record["message"] = "原评论创建回执保留；本次读取的任务日期已变化。"
    record["message"] += comparison_note
    record["message"] += " 两个服务的本人身份关联未验证，计数变化不单独证明本条奖励归因。"
    record["updated_at"] = _now().isoformat(timespec="seconds")
    return listed, attempts


def execute_comment(config, payload, *, journal_root, recheck=False, execution_allowed=None, run_date=None):
    """Persist intent before create; duplicate IDs or uncertain writes never retry."""
    payload = validate_comment_request(payload, recheck=recheck)
    scope = _scope(config)
    directory = Path(journal_root) / scope
    path = directory / ("job-" + _digest(payload["request_id"]) + ".json")
    record = _read(path)
    if record is not None:
        if record.get("request_id") != payload["request_id"] or record.get("scope") != scope:
            raise ValueError("评论执行记录与当前会话不匹配。")
        if not recheck:
            if record.get("payload_hash") != _digest([payload["track_id"], payload["text"]]):
                raise ValueError("相同请求标识不能用于不同评论。")
            return _out(record)
    elif recheck:
        raise ValueError("当前会话和目标下没有此评论执行记录，未重发任何请求。")
    else:
        timestamp = _now().isoformat(timespec="seconds")
        record = {"request_id": payload["request_id"], "scope": scope,
                  "payload_hash": _digest([payload["track_id"], payload["text"]]),
                  "track_id": payload["track_id"], "status": "comment_preflight",
                  "accepted": False, "ambiguous": False, "visible": None,
                  "task_counter_increased": None, "task_complete": None,
                  "counter_before": None, "counter_after": None, "observed_date": None,
                  "created_at": timestamp, "updated_at": timestamp,
                  "message": "评论执行意图已保存，尚未确认提交；不会自动重发。"}
        try:
            _write(path, record, exclusive=True)
        except FileExistsError:
            # Another process owns this request. Do not race its preflight.
            record.update(status="comment_pending", message="相同评论请求已登记，请稍后只读复查。")
            return _out(record)
    content, listed, attempts = {}, {}, []
    if recheck:
        try:
            session = qishui.load_session(config.get("qishui_session_file", ""),
                                          expected_scope=config.get("_session_scope"))
            if any(host not in session["services"] for host in (qishui.API_HOST, qishui.TASK_HOST)):
                raise ValueError("提交并复查需要分别配置汽水 API 与 Webcast 会话。")
            # A preflight/dispatch record may belong to a running process.
            # Neither a successful read nor a failed one may overwrite it.
            if record["status"] in {"comment_preflight", "comment_dispatching", "comment_pending"}:
                return _out({**record, "message": "此请求曾进入执行阶段；不会重发，请核对官方状态。"})
            updated = dict(record)
            listed, attempts = _verify(updated, config, session)
            _write(path, updated)
        except (ValueError, OSError):
            # Preserve durable receipts and active intent when the session or
            # this local update fails. Rechecking must never become a send.
            return _out({**record, "message": "本次只读复查未能完成，原评论执行记录保持不变；没有再次提交。"},
                        listed=listed, attempts=attempts)
        return _out(updated, listed=listed, attempts=attempts)
    try:
        if not _execution_permitted(execution_allowed):
            raise ValueError("汽水执行开关已关闭或连接目标已变化，未提交评论。")
        session = qishui.load_session(config.get("qishui_session_file", ""),
                                      expected_scope=config.get("_session_scope"))
        if any(host not in session["services"] for host in (qishui.API_HOST, qishui.TASK_HOST)):
            raise ValueError("提交并复查需要分别配置汽水 API 与 Webcast 会话。")
        content = qishui.fetch_content_with_fallback(config["qishui_artist_id"],
            session["services"][qishui.API_HOST], track_id=payload["track_id"],
            anchor_uid=config["qishui_anchor_uid"])
        attempts.extend(content.get("attempts") or [])
        artist = content.get("artist") or {}
        if artist.get("id") != config["qishui_artist_id"] or artist.get("anchor_uid") != config["qishui_anchor_uid"]:
            raise ValueError("实时歌手与粉丝团目标未能交叉核对，未提交评论。")
        if not any(t.get("id") == payload["track_id"] and config["qishui_artist_id"] in t.get("artist_ids", [])
                   for t in content.get("tracks", [])):
            raise ValueError("本次实时曲目页没有确认该歌曲属于目标歌手，未提交。")
        listed = _fetch_tasks(config, session["services"][qishui.TASK_HOST])
        attempts.extend(listed.get("attempts") or [])
        before = _counter(listed)
        if before is None or not _fresh_task(listed):
            raise ValueError("尚未取得今天唯一有效的评论任务计数，未提交评论。")
        if run_date is not None and run_date != listed["observed_date"]:
            raise ValueError("评论任务日期已变化，未提交评论。")
        record.update(counter_before=before, observed_date=listed["observed_date"],
                      baseline_observed_at=listed.get("observed_at"))
        if before["completed_num"] >= before["total_num"]:
            record.update(status="comment_not_needed", task_complete=True,
                          message="官方评论任务已经完成，没有重复提交评论。")
            _write(path, record)
            return _out(record, content=content, listed=listed, attempts=attempts)
        if not _execution_permitted(execution_allowed):
            raise ValueError("汽水执行开关已关闭或连接目标已变化，未提交评论。")
        _reserve_comment(directory, record, run_date)
        record.update(status="comment_dispatching", ambiguous=True,
                      message="评论请求已登记为可能发送；不确定结果时禁止重发。")
        _write(path, record)
    except (ValueError, OSError) as exc:
        record.update(status="comment_blocked", message=str(exc) if isinstance(exc, ValueError) else
                      "执行记录未能持久保存，未提交评论。")
        _write(path, record)
        return _out(record, content=content, listed=listed, attempts=attempts)
    if not _execution_permitted(execution_allowed) or not _fresh_task(listed):
        record.update(status="comment_blocked", accepted=False, ambiguous=False,
                      message="执行已停止、连接目标变化或任务进度已过期，未提交评论。")
        _write(path, record)
        return _out(record, content=content, listed=listed, attempts=attempts)
    try:
        submitted = qishui_actions.submit_comment(track_id=payload["track_id"], text=payload["text"],
                                                  service=session["services"][qishui.API_HOST])
    except Exception:
        submitted = {"accepted": False, "ambiguous": True}
    attempts.extend(submitted.get("attempts") or [])
    receipt = submitted.get("receipt_id")
    accepted = (submitted.get("accepted") is True and isinstance(receipt, str)
                and re.fullmatch(r"[1-9][0-9]{0,31}", receipt) is not None)
    record.update(accepted=accepted, visible=submitted.get("visible"),
                  ambiguous=not accepted and (submitted.get("ambiguous") is not False
                  or submitted.get("accepted") is True),
                  status="comment_accepted" if accepted else "comment_rejected",
                  message="评论已返回创建回执，正在只读复查。" if accepted else
                          "评论接口未确认创建成功；没有自动重试。")
    if accepted:
        record["receipt_id"] = receipt
    # Save the result before any reads. A failed verification is never a
    # reason to send the outbound comment again.
    _write(path, record)
    listed, checked = _verify(record, config, session)
    attempts.extend(checked)
    _write(path, record)
    return _out(record, content=content, listed=listed, attempts=attempts)
