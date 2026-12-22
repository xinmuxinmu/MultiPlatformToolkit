"""Fetch a public song page's own audio and play it, then report the time.

The song pages under ``www.douyin.com/qishui/song/<track_id>`` embed a plain
``audio_mp4`` CDN link. Unlike ``luna/media_v2`` it needs no client signature,
and the stream is not encrypted, so it decodes directly. This gives the
listening task a real audio source without starting any client or emulator.
"""
from __future__ import annotations

import io
import re
import time

import httpx

from . import qishui, qishui_listening_audio as audio, qishui_listening_telemetry as telemetry

PAGE = "https://www.douyin.com/qishui/song/{track_id}"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_MAX_PAGE = 4 * 1024 * 1024
_MAX_AUDIO = 32 * 1024 * 1024
_MAX_SECONDS = 600


class AudioError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _unescape(text):
    return text.replace("\\u002F", "/").replace("\\/", "/")


def audio_url(track_id, *, transport=None):
    """Return the public CDN link for one song, or raise a fixed reason."""
    if not qishui._id(track_id):
        raise AudioError("invalid_track")
    headers = {"user-agent": _UA, "accept": "text/html"}
    try:
        with httpx.Client(timeout=httpx.Timeout(25, connect=10), trust_env=False,
                          follow_redirects=True, transport=transport) as client:
            response = client.get(PAGE.format(track_id=track_id), headers=headers)
    except (httpx.HTTPError, OSError):
        raise AudioError("page_unreachable") from None
    if response.status_code != 200 or len(response.content) > _MAX_PAGE:
        raise AudioError("page_unavailable")
    text = _unescape(response.text)
    match = re.search(r'https?://[^\s"\\]+mime_type=audio_mp4[^\s"\\]*', text)
    if not match:
        raise AudioError("audio_link_missing")
    return match.group(0)


def fetch_pcm(track_id, *, transport=None):
    """Download and decode one song into the player's PCM format."""
    link = audio_url(track_id, transport=transport)
    try:
        with httpx.Client(timeout=httpx.Timeout(60, connect=10), trust_env=False,
                          follow_redirects=True, transport=transport) as client:
            response = client.get(link, headers={"user-agent": _UA})
    except (httpx.HTTPError, OSError):
        raise AudioError("audio_unreachable") from None
    if response.status_code != 200 or not response.content:
        raise AudioError("audio_unavailable")
    if len(response.content) > _MAX_AUDIO:
        raise AudioError("audio_oversize")
    return decode_pcm(response.content)


def decode_pcm(data):
    """Decode any container PyAV understands into 16-bit stereo 44.1 kHz PCM."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise AudioError("audio_unavailable")
    try:
        import av
    except ImportError:
        raise AudioError("decoder_unavailable") from None
    try:
        container = av.open(io.BytesIO(bytes(data)))
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=audio.SAMPLE_RATE)
        pcm = bytearray()
        for frame in container.decode(stream):
            for converted in resampler.resample(frame):
                pcm += converted.to_ndarray().tobytes()
        for converted in resampler.resample(None):
            pcm += converted.to_ndarray().tobytes()
        container.close()
    except Exception:
        raise AudioError("decode_failed") from None
    frames = len(pcm) // audio.FRAME_BYTES
    if frames <= 0:
        raise AudioError("decode_empty")
    pcm = bytes(pcm[:frames * audio.FRAME_BYTES])
    seconds = len(pcm) / audio.BYTES_PER_SECOND
    if not 0 < seconds <= _MAX_SECONDS:
        raise AudioError("decode_oversize")
    return {"pcm": pcm, "duration_seconds": seconds}


def play_and_report(config, session, tracks, counter, target, *, on_update=None,
                    max_seconds=2400, stop=None):
    """Play real audio and report each measured pass until the task is done."""
    from . import core
    from . import qishui_listening_report as report
    api_service = (session.get("services") or {}).get(qishui.API_HOST)
    if not isinstance(api_service, dict):
        raise AudioError("session_unavailable")
    if not tracks:
        raise AudioError("invalid_track")
    context = report.load_reporting_context(config, api_service, folder=core.HOME / "qishui_jobs")
    started_at = time.monotonic()
    played = 0.0
    index = 0
    while time.monotonic() - started_at < max_seconds:
        if callable(stop) and stop() is True:
            return {"ok": False, "stopped": True, "completed": None, "total": None,
                    "played_seconds": round(played, 1), "tracks": index,
                    "message": "已请求停止，真实播放已中断；未确认的时长不补报。"}
        seen = counter()
        if seen is None:
            raise AudioError("counter_unavailable")
        if seen[0] >= min(target, seen[1]):
            return {"ok": True, "stopped": False, "completed": seen[0], "total": seen[1],
                    "played_seconds": round(played, 1), "tracks": index}
        track = tracks[index % len(tracks)]
        try:
            sample = fetch_pcm(track["id"])
        except AudioError:
            index += 1
            if index % len(tracks) == 0:
                raise
            continue
        pcm, seconds = sample["pcm"], sample["duration_seconds"]
        if seconds > _MAX_SECONDS:
            seconds = float(int(pcm.__len__() // audio.BYTES_PER_SECOND))
            pcm = pcm[:int(seconds) * audio.BYTES_PER_SECOND]
        session_id = str(__import__("uuid").uuid4())
        artist = track.get("artist_id") or config.get("qishui_artist_id", "")
        anchor = track.get("anchor_uid") or config.get("qishui_anchor_uid", "")
        duration_ms = int(seconds * 1000)
        before = time.time()
        telemetry.send_start(context, track_id=track["id"], artist_id=artist, anchor_uid=anchor,
                             session_id=session_id, started_at=before, duration_ms=duration_ms,
                             is_preview=False)
        handle = audio.start_playback(pcm, expected_seconds=seconds)
        try:
            handle.wait()
        finally:
            handle.stop()
        ended = time.time()
        telemetry.send_finish(context, track_id=track["id"], artist_id=artist, anchor_uid=anchor,
                              session_id=session_id, started_at=before, ended_at=ended,
                              measured_seconds=min(seconds, ended - before),
                              duration_ms=duration_ms, is_preview=False)
        played += min(seconds, ended - before)
        index += 1
        if on_update is not None:
            try:
                on_update({"tracks": index, "played_seconds": round(played, 1)})
            except Exception:
                pass
    return {"ok": False, "played_seconds": round(played, 1), "tracks": index,
            "message": "真实播放未在限定时间内达到官方目标。"}
