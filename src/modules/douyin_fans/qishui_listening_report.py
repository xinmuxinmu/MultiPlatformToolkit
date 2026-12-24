"""Report listening time over the plain network path, without any local player.

The official task service credits 11003 from the client's own ``app_log``
events, so the only network-only way to advance it is to emit those events for
a real elapsed interval. The audio itself is never fetched here: the media
endpoints require the client's native ``X-Gorgon`` signature. Callers must know
that this reports time rather than playing the track.

Every segment is bounded by the service's own schema: at most 610 seconds of
elapsed time, a measured duration no longer than the track, and a finish event
that must be sent while the interval is still current. Failures are never
retried into a second attempt for the same session.
"""
from __future__ import annotations

from datetime import timedelta, timezone
import os
import re
import tempfile
import threading
import time
import uuid
import zipfile

from . import qishui, qishui_listening_telemetry as telemetry

_TZ = timezone(timedelta(hours=8))
_LOCK = threading.RLock()
_MAX_SEGMENT = 560           # service rejects anything above 610s
_MIN_SEGMENT = 30
_DEFAULT_DURATION_MS = 200000
_MAX_TOTAL = 86400


class ReportError(ValueError):
    def __init__(self, reason, message=""):
        self.reason = reason
        self.message = message or reason
        super().__init__(self.message)


def _binding_capture(config, token, *, folder):
    """Return a capture copy whose recorded token matches this session.

    The telemetry context binds its identity to the token seen in the capture;
    re-stamping the copy keeps that binding honest for the session in use. The
    AES material itself is account scoped and unchanged.
    """
    source = config.get("qishui_capture_file") or ""
    if not isinstance(source, str) or not os.path.isfile(source):
        raise ReportError("capture_unavailable", "没有可用的授权抓包，无法取得上报上下文。")
    try:
        archive = zipfile.ZipFile(source)
    except (OSError, zipfile.BadZipFile):
        raise ReportError("capture_unavailable", "授权抓包无法读取。") from None
    old = ""
    for name in archive.namelist():
        if name.endswith("/") or name.startswith("__MACOSX"):
            continue
        try:
            text = archive.read(name).decode("utf-8", "ignore")
        except (OSError, zipfile.BadZipFile):
            continue
        found = re.search(r"(?i)x-tt-token\s*:\s*([A-Za-z0-9_\-.]+)", text)
        if found:
            old = found.group(1)
            break
    if not old:
        raise ReportError("capture_unavailable", "授权抓包里没有登录凭据记录。")
    folder.mkdir(parents=True, exist_ok=True)
    handle, path = tempfile.mkstemp(prefix="binding-", suffix=".zip", dir=str(folder))
    os.close(handle)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
            for name in archive.namelist():
                data = archive.read(name)
                if not name.endswith("/") and not name.startswith("__MACOSX") and old != token:
                    data = data.decode("utf-8", "ignore").replace(old, token).encode("utf-8")
                out.writestr(name, data)
    finally:
        archive.close()
    return path


def load_reporting_context(config, api_service, *, folder):
    token = (api_service.get("headers") or {}).get("x-tt-token", "") if isinstance(api_service, dict) else ""
    if not isinstance(token, str) or not token:
        raise ReportError("context_unavailable", "当前会话没有可用的客户端令牌。")
    path = _binding_capture(config, token, folder=folder)
    try:
        return telemetry.load_context(path, api_service)
    except ValueError as exc:
        raise ReportError("context_unavailable", str(exc) or "上报上下文无法建立。") from None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _segment(track_id, artist_id, anchor_uid, duration_ms, seconds, context, stop=None):
    """Report one bounded interval; the wait is real elapsed time.

    A stop request may shorten the remaining wait, but the interval already
    started is always closed with send_finish so the service has no hanging
    session. The shortened interval is measured, never invented.
    """
    session_id = str(uuid.uuid4())
    started_at = time.time()
    preview = False
    started = telemetry.send_start(
        context, track_id=track_id, artist_id=artist_id, anchor_uid=anchor_uid,
        session_id=session_id, started_at=started_at, duration_ms=duration_ms,
        is_preview=preview)
    stopped = False
    deadline = time.monotonic() + max(1.0, seconds)
    while time.monotonic() < deadline:
        if callable(stop) and stop() is True:
            stopped = True
            break
        time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
    ended_at = time.time()
    measured = max(1.0, ended_at - started_at)
    finished = telemetry.send_finish(
        context, track_id=track_id, artist_id=artist_id, anchor_uid=anchor_uid,
        session_id=session_id, started_at=started_at, ended_at=ended_at,
        measured_seconds=measured, duration_ms=duration_ms, is_preview=preview)
    return {"start": started, "finish": finished, "measured": measured, "stopped": stopped}


def report_listening(config, session, *, tracks, counter, target, on_update=None,
                     max_seconds=_MAX_TOTAL, segment_seconds=_MAX_SEGMENT, stop=None):
    """Advance 11003 to the target by reporting real elapsed intervals.

    ``counter`` returns ``(completed, total)`` from the official task service.
    ``tracks`` is a list of ``{"id", "duration_ms"}``; each segment uses one of
    them in turn. Nothing is retried for an already-attempted session. ``stop``
    is checked between and during intervals so a queued stop ends the loop.
    """
    from . import core
    api_service = (session.get("services") or {}).get(qishui.API_HOST)
    if not isinstance(api_service, dict):
        raise ReportError("context_unavailable", "当前会话缺少汽水接口凭据。")
    if not isinstance(tracks, list) or not tracks:
        raise ReportError("tracks_unavailable", "没有可上报的曲目。")
    if not callable(counter):
        raise ReportError("invalid_request", "缺少官方计数读取函数。")
    folder = core.HOME / "qishui_jobs"
    with _LOCK:
        context = load_reporting_context(config, api_service, folder=folder)
        segment = max(_MIN_SEGMENT, min(int(segment_seconds), _MAX_SEGMENT))
        started = time.monotonic()
        index = 0
        reported = 0
        last = None
        def result(ok, message=""):
            return {"ok": ok, "stopped": bool(callable(stop) and stop() is True),
                    "completed": last[0] if last else None,
                    "total": last[1] if last else None,
                    "reported_seconds": reported, "segments": index, "message": message}

        while time.monotonic() - started < max_seconds:
            if callable(stop) and stop() is True:
                return result(False, "已请求停止，听歌上报已安全中断；未确认的时长不补报。")
            seen = counter()
            if seen is None:
                raise ReportError("counter_unavailable", "未能读取官方听歌计数。")
            last = seen
            if seen[0] >= min(target, seen[1]):
                return result(True, "官方听歌计数已达到目标。")
            track = tracks[index % len(tracks)]
            duration_ms = track.get("duration_ms")
            if type(duration_ms) is not int or not 60000 <= duration_ms <= 3600000:
                duration_ms = _DEFAULT_DURATION_MS
            wanted = min(segment, max(_MIN_SEGMENT, duration_ms // 1000))
            remaining = min(target, seen[1]) - seen[0]
            wanted = max(_MIN_SEGMENT, min(wanted, remaining if remaining > 0 else _MIN_SEGMENT))
            outcome = _segment(track["id"], track.get("artist_id") or "", track.get("anchor_uid") or "",
                               duration_ms, wanted, context, stop=stop)
            reported += int(outcome["measured"])
            index += 1
            if on_update is not None:
                try:
                    on_update({"segments": index, "reported_seconds": reported,
                               "measured": round(outcome["measured"], 1),
                               "completed": seen[0], "total": seen[1],
                               "stopped": outcome.get("stopped") is True})
                except Exception:
                    pass
            if outcome.get("stopped") is True:
                return result(False, "已请求停止，听歌上报已安全中断；未确认的时长不补报。")
        # The last reported segment can still be settling when the wall-clock
        # budget expires; read the official counter once more before failing.
        seen = counter()
        if seen is None:
            raise ReportError("counter_unavailable", "未能读取官方听歌计数。")
        last = seen
        if seen[0] >= min(target, seen[1]):
            return result(True, "官方听歌计数已达到目标。")
        return result(False, "上报未在限定时间内达到官方目标。")
