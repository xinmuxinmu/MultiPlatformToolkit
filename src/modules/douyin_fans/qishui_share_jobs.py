"""Explicit conversation shares with private selections and durable no-retry jobs.

Preparing a selection only reads the current catalogue, task and recipient list.
Only a selected, revalidated conversation can receive one live song card.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import uuid

from . import qishui, qishui_jobs, qishui_share

_SHANGHAI = timezone(timedelta(hours=8))
_SELECTION_TTL = timedelta(minutes=5)
_PUBLIC_FIELDS = ("request_id", "status", "accepted", "ambiguous",
                  "task_counter_increased", "task_complete", "counter_before",
                  "counter_after", "observed_date", "verification_observed_date", "counter_comparable",
                  "message", "created_at", "updated_at")


def _now():
    return datetime.now(_SHANGHAI)


def validate_share_request(value, *, recheck=False):
    required = {"request_id"} if recheck else {"request_id", "selection_id", "track_id", "recipient_key"}
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError("分享需要请求标识、本次选择记录、曲目和明确接收对象；复查只需要请求标识。")
    identifier = value.get("request_id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", identifier):
        raise ValueError("分享请求标识无效。")
    if not recheck:
        for key in ("selection_id", "recipient_key"):
            if not isinstance(value.get(key), str) or not re.fullmatch(r"[a-f0-9]{32}", value[key]):
                raise ValueError("请先读取本次分享对象并明确选择。")
        track = value.get("track_id")
        if not isinstance(track, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", track):
            raise ValueError("请选择有效的分享歌曲。")
    return dict(value)


def _directory(config, root):
    return Path(root) / qishui_jobs._scope(config) / "share"


def _read(path):
    try:
        return qishui_jobs._read(path)
    except ValueError:
        raise ValueError("分享执行或选择记录无法核对，已停止以避免误发或重复发送。") from None


def _session(config, *, require_api=True):
    scope = config.get("_session_scope")
    if not isinstance(scope, str) or not re.fullmatch(r"[a-f0-9]{64}", scope):
        raise ValueError("请先固定本机汽水会话，再操作分享。")
    session = qishui.load_session(config.get("qishui_session_file", ""), expected_scope=scope)
    required = (qishui.API_HOST, qishui.TASK_HOST) if require_api else (qishui.TASK_HOST,)
    if any(host not in session["services"] for host in required):
        raise ValueError("分享提交需要汽水 API 和任务服务各自的会话；复查需要任务会话。")
    return session


def _fresh(listed):
    observed = qishui_jobs._observed_time(listed.get("observed_at"))
    return (observed is not None and listed.get("observed_date") == _now().date().isoformat()
            and observed.astimezone(_SHANGHAI).date().isoformat() == listed["observed_date"]
            and abs((_now() - observed).total_seconds()) <= _SELECTION_TTL.total_seconds())


def _counter(listed):
    if not listed.get("ok"):
        return None
    rows = [row for row in listed.get("tasks", []) if row.get("api_task_type") == 11005]
    if len(rows) != 1:
        return None
    progress = rows[0].get("progress") or {}
    completed, total = progress.get("completed_num"), progress.get("total_num")
    if type(completed) is not int or type(total) is not int or not 0 <= completed <= total or total <= 0:
        return None
    return {"completed_num": completed, "total_num": total}


def _tasks(config, session):
    return qishui_jobs._fetch_tasks(config, session["services"][qishui.TASK_HOST])


def _content(config, session, *, track_id=None):
    content = qishui.fetch_content_with_fallback(config["qishui_artist_id"],
        session["services"][qishui.API_HOST], track_id=track_id,
        capture_path=config.get("qishui_capture_file"), anchor_uid=config["qishui_anchor_uid"])
    artist = content.get("artist") or {}
    if artist.get("id") != config["qishui_artist_id"] or artist.get("anchor_uid") != config["qishui_anchor_uid"]:
        raise ValueError("实时歌手资料与所选粉丝团未能交叉核对，未准备或发送分享。")
    return content


def _tracks(content, config):
    return [{"id": track["id"], "name": track.get("name") or "未命名歌曲"}
            for track in content.get("tracks", [])[:200]
            if isinstance(track, dict) and re.fullmatch(r"[1-9][0-9]{0,31}", str(track.get("id") or ""))
            and config["qishui_artist_id"] in track.get("artist_ids", [])]


def _candidates(reply):
    """No implicit or ambiguous recipient: require unique named conversations."""
    if not reply.get("available"):
        return []
    candidates = reply.get("candidates")
    if not isinstance(candidates, list) or len(candidates) > 200:
        return []
    valid = [row for row in candidates if isinstance(row, dict)
             and isinstance(row.get("conversation_id"), str)
             and re.fullmatch(r"[1-9][0-9]{0,31}", row["conversation_id"])
             and isinstance(row.get("label"), str) and row["label"].strip()]
    labels = Counter(row["label"] for row in valid)
    identities = Counter(row["conversation_id"] for row in valid)
    return [row for row in valid if labels[row["label"]] == 1 and identities[row["conversation_id"]] == 1][:50]


def _bundle(record, *, content=None, listed=None, attempts=()):
    job = {key: record[key] for key in _PUBLIC_FIELDS if key in record}
    return {"result": {"status": record["status"], "verified": False,
                       "message": record["message"], "share_job": job},
            "share_job": job, "content": content or {}, "listed": listed or {}, "attempts": list(attempts)}


def prepare_share(config, *, journal_root):
    content, listed, attempts = {}, {}, []
    prepared = {"available": False, "selection_id": "", "recipients": [], "tracks": [],
                "prepared_at": None, "expires_at": None, "message": ""}
    try:
        session = _session(config)
        content = _content(config, session)
        attempts.extend(content.get("attempts") or [])
        tracks = _tracks(content, config)
        if not tracks:
            raise ValueError("本次曲目页没有可确认的目标歌手歌曲。")
        listed = _tasks(config, session)
        attempts.extend(listed.get("attempts") or [])
        counter = _counter(listed)
        if counter is None or not _fresh(listed):
            raise ValueError("尚未读取今天唯一且有效的分享任务，请先核对会话和服务端时间。")
        if counter["completed_num"] >= counter["total_num"]:
            raise ValueError("官方分享任务已完成，本次没有准备发送对象。")
        reply = qishui_share.fetch_recipients(session["services"][qishui.API_HOST])
        attempts.extend(reply.get("attempts") or [])
        recipients = _candidates(reply)
        if not recipients:
            raise ValueError("本次未能读取可明确识别的接收会话；不选择个人或历史接收对象。")
        identifier = uuid.uuid4().hex
        now = _now()
        prepared.update(available=True, selection_id=identifier, prepared_at=now.isoformat(timespec="seconds"),
                        expires_at=(now + _SELECTION_TTL).isoformat(timespec="seconds"), tracks=tracks)
        mapping = {}
        for row in recipients:
            key = uuid.uuid4().hex
            mapping[key] = {"conversation_id": row["conversation_id"], "label_hash": qishui_jobs._digest(row["label"])}
            prepared["recipients"].append({"key": key, "label": row["label"]})
        private = {"scope": qishui_jobs._scope(config), "selection_id": identifier,
                   "prepared_at": prepared["prepared_at"], "expires_at": prepared["expires_at"],
                   "recipients": mapping, "tracks": [row["id"] for row in tracks]}
        qishui_jobs._write(_directory(config, journal_root) / ("selection-" + identifier + ".json"),
                            private, exclusive=True)
        prepared["message"] = "已只读准备本次歌曲和接收会话；请明确选择，五分钟内有效。"
    except (ValueError, OSError) as exc:
        prepared.update(available=False, selection_id="", recipients=[], tracks=[], prepared_at=None, expires_at=None,
                        message=str(exc) if isinstance(exc, ValueError) else "分享选择记录无法保存，未准备发送。")
    result = {"status": "share_prepared" if prepared["available"] else "share_prepare_blocked",
              "verified": False, "message": prepared["message"]}
    return {"result": result, "share_prepare": prepared, "content": content, "listed": listed, "attempts": attempts}


def _selection(config, payload, root):
    record = _read(_directory(config, root) / ("selection-" + payload["selection_id"] + ".json"))
    if (not record or record.get("selection_id") != payload["selection_id"]
            or record.get("scope") != qishui_jobs._scope(config)):
        raise ValueError("当前会话和目标没有这份分享选择记录，请重新读取。")
    created, expires = (qishui_jobs._observed_time(record.get(key)) for key in ("prepared_at", "expires_at"))
    now = _now()
    if (created is None or expires is None or not created <= now < expires
            or expires - created > _SELECTION_TTL or expires <= created
            or created.astimezone(_SHANGHAI).date() != now.date()):
        raise ValueError("分享选择已过期或日期变化，请重新读取并明确选择。")
    recipient = (record.get("recipients") or {}).get(payload["recipient_key"])
    if not isinstance(recipient, dict) or payload["track_id"] not in (record.get("tracks") or []):
        raise ValueError("曲目或接收对象不属于本次明确选择，未发送。")
    return recipient


def _verify(record, config, session):
    try:
        listed = _tasks(config, session)
    except Exception:
        listed = {}
    after = _counter(listed)
    before = record.get("counter_before")
    baseline = qishui_jobs._observed_time(record.get("baseline_observed_at"))
    observed = qishui_jobs._observed_time(listed.get("observed_at"))
    comparable = (after is not None and before is not None and _fresh(listed)
                  and listed.get("observed_date") == record.get("observed_date")
                  and baseline is not None and observed >= baseline and before["total_num"] == after["total_num"])
    record.update(counter_after=after if comparable else None,
                  task_counter_increased=after["completed_num"] > before["completed_num"] if comparable else None,
                  task_complete=after["completed_num"] >= after["total_num"] if comparable else None)
    if record.get("accepted"):
        record["status"] = "share_counter_increased" if record.get("task_counter_increased") else "share_accepted"
        record["message"] = ("接口已返回所选会话的发送回执；配置的分享任务计数已增加。"
                             if record.get("task_counter_increased") else
                             "接口已返回所选会话的发送回执；尚未确认同日分享任务计数增加，可只读复查。")
    elif record.get("ambiguous"):
        record.update(status="share_ambiguous", message="分享请求结果不明确，已阻止重发；请只读复查并核对官方状态。")
    else:
        record["message"] = "本请求没有确认发送成功；本次仅复查，未再次发送。"
    comparison_note = qishui_jobs._comparison_note(record, listed, comparable)
    if comparison_note and record.get("accepted"):
        record["message"] = "原会话发送回执保留；本次读取的任务日期已变化。"
    record["message"] += comparison_note
    record["message"] += " 发送回执不等于接收方已读；两服务的本人身份关联与奖励归因尚未验证。"
    record["updated_at"] = _now().isoformat(timespec="seconds")
    return listed


def execute_share(config, payload, *, journal_root, recheck=False, execution_allowed=None):
    payload = validate_share_request(payload, recheck=recheck)
    directory = _directory(config, journal_root)
    scope = qishui_jobs._scope(config)
    path = directory / ("share-job-" + qishui_jobs._digest(payload["request_id"]) + ".json")
    record = _read(path)
    if record is not None:
        if record.get("request_id") != payload["request_id"] or record.get("scope") != scope:
            raise ValueError("分享执行记录与当前会话目标不匹配。")
        if not recheck:
            if record.get("payload_hash") != qishui_jobs._digest(payload):
                raise ValueError("相同请求标识不能用于不同分享。")
            return _bundle(record)
    elif recheck:
        raise ValueError("当前会话和目标下没有此分享记录，未发送任何内容。")
    else:
        timestamp = _now().isoformat(timespec="seconds")
        record = {"request_id": payload["request_id"], "scope": scope,
                  "payload_hash": qishui_jobs._digest(payload), "status": "share_preflight",
                  "accepted": False, "ambiguous": False, "counter_before": None, "counter_after": None,
                  "task_counter_increased": None, "task_complete": None, "observed_date": None,
                  "created_at": timestamp, "updated_at": timestamp,
                  "message": "分享执行意图已保存；尚未确认发送，不会自动重发。"}
        try:
            qishui_jobs._write(path, record, exclusive=True)
        except FileExistsError:
            return _bundle({**record, "status": "share_pending", "message": "相同分享请求已登记，请稍后只读复查。"})
    content, listed, attempts = {}, {}, []
    if recheck:
        try:
            session = _session(config, require_api=False)
            if record["status"] in {"share_preflight", "share_dispatching", "share_pending"}:
                # Another process may still own the job. Read task state, but
                # do not overwrite its intent or infer a send receipt.
                listed = _tasks(config, session)
                return _bundle({**record, "message": "此分享请求曾进入执行阶段；本次只读任务，未重发。"},
                               listed=listed, attempts=listed.get("attempts") or [])
            updated = dict(record)
            listed = _verify(updated, config, session)
            qishui_jobs._write(path, updated)
        except (ValueError, OSError):
            # A failed read or local update must never downgrade an accepted
            # receipt or overwrite an execution another process may own.
            return _bundle({**record, "message": "本次只读复查未能完成，原分享执行记录保持不变；没有再次发送。"},
                           listed=listed, attempts=listed.get("attempts") or [])
        return _bundle(updated, listed=listed, attempts=listed.get("attempts") or [])
    try:
        if not qishui_jobs._execution_permitted(execution_allowed):
            raise ValueError("汽水执行开关已关闭或连接目标已变化，未发送分享。")
        session = _session(config)
        recipient = _selection(config, payload, journal_root)
        content = _content(config, session, track_id=payload["track_id"])
        attempts.extend(content.get("attempts") or [])
        if payload["track_id"] not in [row["id"] for row in _tracks(content, config)]:
            raise ValueError("本次实时曲目页未确认所选歌曲属于目标歌手，未分享。")
        listed = _tasks(config, session)
        attempts.extend(listed.get("attempts") or [])
        before = _counter(listed)
        if before is None or not _fresh(listed):
            raise ValueError("尚未读取今天唯一有效的分享任务计数，未发送。")
        record.update(counter_before=before, observed_date=listed["observed_date"],
                      baseline_observed_at=listed.get("observed_at"))
        if before["completed_num"] >= before["total_num"]:
            record.update(status="share_not_needed", task_complete=True, message="官方分享任务已经完成，没有重复发送。")
            qishui_jobs._write(path, record)
            return _bundle(record, content=content, listed=listed, attempts=attempts)
        live = qishui_share.fetch_recipients(session["services"][qishui.API_HOST])
        attempts.extend(live.get("attempts") or [])
        matched = [row for row in _candidates(live) if row["conversation_id"] == recipient.get("conversation_id")
                   and qishui_jobs._digest(row["label"]) == recipient.get("label_hash")]
        if len(matched) != 1:
            raise ValueError("所选会话在实时名单中未得到唯一确认或名称已变化，未发送。")
        track = qishui_share.fetch_share_track(track_id=payload["track_id"], artist_id=config["qishui_artist_id"],
                                                service=session["services"][qishui.API_HOST])
        attempts.extend(track.get("attempts") or [])
        public_track = track.get("track") or {}
        if (not track.get("available") or public_track.get("id") != payload["track_id"]
                or config["qishui_artist_id"] not in public_track.get("artist_ids", [])):
            raise ValueError("实时歌曲卡片或歌手归属不能确认，未分享。")
        card = track.get("card")
        conversation = matched[0]["conversation_id"]
        qishui_share.validate_share(conversation, card)
        if not _fresh(listed):
            raise ValueError("提交前任务观测已过期，未分享，请重新读取。")
        # Recheck local selection TTL immediately before reserving dispatch.
        _selection(config, payload, journal_root)
        if not qishui_jobs._execution_permitted(execution_allowed):
            raise ValueError("汽水执行开关已关闭或连接目标已变化，未发送分享。")
        fingerprint = qishui_jobs._digest([payload["track_id"], conversation])
        try:
            qishui_jobs._write(directory / ("reserved-" + fingerprint + ".json"),
                                {"request_id": payload["request_id"]}, exclusive=True)
        except FileExistsError:
            raise ValueError("同一歌曲与接收会话已有发送记录，已阻止重复发送，请复查原请求。") from None
        record.update(status="share_dispatching", ambiguous=True,
                      message="分享已登记为可能发送；不确定结果时禁止自动重发。")
        qishui_jobs._write(path, record)
    except (ValueError, OSError) as exc:
        record.update(status="share_blocked", message=str(exc) if isinstance(exc, ValueError) else
                      "分享执行记录无法保存，未发送内容。")
        qishui_jobs._write(path, record)
        return _bundle(record, content=content, listed=listed, attempts=attempts)
    if not qishui_jobs._execution_permitted(execution_allowed):
        record.update(status="share_blocked", accepted=False, ambiguous=False,
                      message="汽水执行开关已关闭或连接目标已变化，未发送分享；此请求不会重发。")
        qishui_jobs._write(path, record)
        return _bundle(record, content=content, listed=listed, attempts=attempts)
    try:
        submitted = qishui_share.submit_share(conversation_id=conversation, card=card,
                                                service=session["services"][qishui.API_HOST])
    except Exception:
        submitted = {"accepted": False, "ambiguous": True}
    attempts.extend(submitted.get("attempts") or [])
    accepted = submitted.get("accepted") is True
    record.update(accepted=accepted, ambiguous=not accepted and submitted.get("ambiguous") is not False,
                  status="share_accepted" if accepted else "share_rejected",
                  message="已保存所选会话的发送回执，正在只读复查任务。" if accepted else
                          "接口未确认所选会话发送成功，没有重试。")
    qishui_jobs._write(path, record)
    listed = _verify(record, config, session)
    attempts.extend(listed.get("attempts") or [])
    qishui_jobs._write(path, record)
    return _bundle(record, content=content, listed=listed, attempts=attempts)
