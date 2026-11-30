"""Experimental HTTP audio processing; no playback-device or task-report API.

PCM samples are consumed against the monotonic clock. This establishes measured
media processing only; it does not establish medal listening credit. The child
decoder receives media bytes, never account credentials or signed media URLs.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit


class AudioHTTPError(Exception):
    pass


@dataclass(frozen=True)
class FreeTrack:
    song_id: int
    mid: str
    seconds: int
    singer_mid: str
    song_type: int = 0


def free_tracks(client, singer_mid: str, *, count=6) -> list[FreeTrack]:
    if not isinstance(singer_mid, str) or not re.fullmatch(r"[A-Za-z0-9]{10,20}", singer_mid):
        raise AudioHTTPError("歌手参数无效")
    if type(count) is not int or not 1 <= count <= 20:
        raise AudioHTTPError("歌曲查询数量超出限制")
    try:
        code, data = client._medal_call("music.UnifiedHomepage.UnifiedHomepageSrv", "GetSongList", {
            "SingerMid": singer_mid, "TabID": "song_sing", "Order": 1, "PageSize": count})
    except Exception:
        raise AudioHTTPError("歌曲元数据 HTTP 查询失败") from None
    if code != 0 or not isinstance(data, dict) or not isinstance(data.get("List"), list):
        raise AudioHTTPError("歌曲元数据未确认成功")
    tracks = []
    for song in data["List"][:count]:
        if not isinstance(song, dict):
            continue
        pay = song.get("pay")
        if not isinstance(pay, dict) or type(pay.get("pay_play")) is not int or pay["pay_play"] != 0:
            continue
        singers = song.get("singer")
        if not isinstance(singers, list) or not any(
                isinstance(s, dict) and s.get("mid") == singer_mid for s in singers):
            continue
        sid, mid, seconds = song.get("id"), song.get("mid"), song.get("interval")
        if (type(sid) is not int or sid <= 0 or not isinstance(mid, str)
                or not re.fullmatch(r"[A-Za-z0-9]{10,20}", mid)
                or type(seconds) is not int or not 10 <= seconds <= 600
                or type(song.get("type")) is not int or song["type"] != 0):
            continue
        tracks.append(FreeTrack(sid, mid, seconds, singer_mid))
    return tracks


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _media_url(base, relative):
    try:
        if not isinstance(base, str) or not isinstance(relative, str) or not relative:
            raise ValueError
        if any(ord(c) < 32 or ord(c) == 127 for c in base + relative):
            raise ValueError
        rel = urlsplit(relative)
        if rel.scheme or rel.netloc or relative.startswith(("/", "\\")):
            raise ValueError
        parsed = urlsplit(urljoin(base, relative))
        host = (parsed.hostname or "").lower()
        if (parsed.scheme not in ("http", "https") or parsed.username or parsed.password
                or host != "aqqmusic.tc.qq.com"
                or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
                or parsed.fragment or not parsed.path.lower().endswith(".m4a")
                or parsed.path.rsplit("/", 1)[-1].upper().startswith(("RS", "F0"))):
            raise ValueError
        return urlunsplit(parsed._replace(scheme="https", netloc=host))
    except (TypeError, ValueError):
        raise AudioHTTPError("音频响应缺少受支持的官方完整音源地址") from None


def session_guid(client) -> str:
    for item in str(client.cookie).split(";"):
        name, _, value = item.strip().partition("=")
        if name == "pgv_pvid" and re.fullmatch(r"[0-9]{1,24}", value):
            return value
    return str(secrets.randbelow(9_000_000_000) + 1_000_000_000)


def _download_audio(response, max_bytes, cancel=None):
    started, chunks, size = time.monotonic(), [], 0
    while True:
        if cancel is not None and cancel.is_set():
            raise AudioHTTPError("音频获取已取消")
        if time.monotonic() - started > 45:
            raise AudioHTTPError("完整音频获取超过总时间限制")
        chunk = response.read1(min(65_536, max_bytes - size + 1))
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise AudioHTTPError("完整音频超过大小限制")
        chunks.append(chunk)
    return b"".join(chunks)


def fetch_free_audio(client, track: FreeTrack, *, max_bytes=16_000_000, guid=None, cancel=None) -> bytes:
    """Fetch a server-authorized free M4A, without sending cookies to the CDN."""
    if not isinstance(track, FreeTrack) or type(max_bytes) is not int or not 1 <= max_bytes <= 16_000_000:
        raise AudioHTTPError("音频参数无效")
    # This is an independent random web session GUID, not a native device ID.
    guid = session_guid(client) if guid is None else guid
    if not isinstance(guid, str) or not re.fullmatch(r"[0-9]{1,24}", guid):
        raise AudioHTTPError("音频会话参数无效")
    try:
        code, data = client._medal_call("vkey.GetVkeyServer", "CgiGetVkey", {
            "guid": guid, "songmid": [track.mid], "songtype": [track.song_type],
            "uin": str(client.uin), "loginflag": 1, "platform": "20"})
        if code != 0 or not isinstance(data, dict):
            raise ValueError
        items, bases = data.get("midurlinfo"), data.get("sip")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise ValueError
        if not isinstance(bases, list) or not bases:
            raise ValueError
        item = items[0]
        if item.get("songmid") != track.mid or item.get("result", 0) not in (0, "0"):
            raise ValueError
        url = _media_url(bases[0], item.get("purl"))
        request = urllib.request.Request(url, headers={
            "User-Agent": "MultiPlatformToolkit/HTTP-audio-research",
            "Referer": "https://y.qq.com/", "Accept": "audio/mp4,audio/*;q=0.9"})
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=10) as response:
            if response.status != 200:
                raise ValueError
            content_type = (response.headers.get("Content-Type") or "").split(";", 1)[0].lower()
            if content_type not in ("audio/mp4", "audio/x-m4a", "audio/m4a", "application/octet-stream"):
                raise ValueError
            length = response.headers.get("Content-Length")
            if not isinstance(length, str) or not re.fullmatch(r"[0-9]+", length):
                raise ValueError
            length = int(length)
            if not 1 <= length <= max_bytes:
                raise ValueError
            raw = _download_audio(response, max_bytes, cancel)
        if len(raw) != length:
            raise ValueError
        return raw
    except Exception:
        # Neither ffmpeg arguments nor errors contain the signed URL or Cookie.
        raise AudioHTTPError("完整免费音频 HTTP 获取未确认成功") from None


def _consume_pcm(read, seconds, *, clock=time.monotonic, sleep=time.sleep, cancel=None, progress=None):
    samples, started = 0, None
    while True:
        if cancel is not None and cancel.is_set():
            raise AudioHTTPError("媒体处理已取消，未报告听歌完成")
        chunk = read(24_000)  # 250 ms of mono signed-16-bit PCM at 48 kHz.
        if not chunk:
            break
        if len(chunk) % 2:
            raise AudioHTTPError("解码输出包含不完整音频采样")
        ready = clock()
        if started is None:
            started = ready
        samples += len(chunk) // 2
        position = samples / 48_000
        if position > seconds + 2:
            raise AudioHTTPError("实际音频时长超出元数据范围，未报告完成")
        # Decoder/network stalls do not count as sample consumption. Never catch
        # up by swallowing buffered samples faster after a blocking read.
        remaining = ready + len(chunk) / 96_000 - clock()
        if remaining > 0:
            if cancel is not None:
                if cancel.wait(remaining):
                    raise AudioHTTPError("媒体处理已取消，未报告听歌完成")
            else:
                sleep(remaining)
        if progress is not None:
            progress({"processed_seconds": position, "elapsed_seconds": clock() - started})
    elapsed = clock() - started if started is not None else 0
    if cancel is not None and cancel.is_set():
        raise AudioHTTPError("媒体处理已取消，未报告听歌完成")
    if samples == 0 or abs(samples / 48_000 - seconds) > 2:
        raise AudioHTTPError("实际解码时长不足或不符，未报告听歌完成")
    return {"decoded_samples": samples, "sample_rate": 48_000,
            "processed_seconds": samples / 48_000, "elapsed_seconds": elapsed}


def decode_realtime(media: bytes, expected_seconds: float, *, cancel=None, progress=None) -> dict:
    """Decode to a bounded stdout pipe; consume PCM in measured real time.

    No OS audio device, browser, native QQ bridge, or statistics endpoint is used.
    A successful result explicitly leaves medal task verification false.
    """
    if (not isinstance(media, bytes) or not 1 <= len(media) <= 16_000_000
            or type(expected_seconds) not in (int, float) or not math.isfinite(expected_seconds)
            or not 0 < expected_seconds <= 600):
        raise AudioHTTPError("音频解码参数无效")
    decoder = shutil.which("ffmpeg")
    if not decoder:
        raise AudioHTTPError("未找到纯计算音频解码器 ffmpeg")
    command = [decoder, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
               "-protocol_whitelist", "pipe", "-i", "pipe:0",
               "-map", "0:a:0", "-vn", "-sn", "-dn",
               "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"]
    process = None
    writer = None
    watcher = None
    stop_watch = threading.Event()
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        def feed():
            try:
                process.stdin.write(media)
                process.stdin.close()
            except (OSError, ValueError):
                pass

        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        deadline = time.monotonic() + expected_seconds + 30

        def watch():
            while not stop_watch.wait(.1):
                if time.monotonic() > deadline or (cancel is not None and cancel.is_set()):
                    try:
                        if process.poll() is None:
                            process.kill()
                    except OSError:
                        pass
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        result = _consume_pcm(process.stdout.read, expected_seconds, cancel=cancel, progress=progress)
        if process.wait(timeout=3) != 0:
            raise AudioHTTPError("音频解码器未正常结束，未报告完成")
        return {**result, "ended": True, "decoder": "ffmpeg-pipe", "task_verified": False}
    except AudioHTTPError:
        raise
    except Exception:
        raise AudioHTTPError("纯计算音频处理失败，未报告听歌完成") from None
    finally:
        stop_watch.set()
        if watcher is not None:
            watcher.join(timeout=1)
        if process is not None:
            try:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if writer is not None:
                writer.join(timeout=1)
            for pipe in (process.stdin, process.stdout):
                try:
                    if pipe is not None:
                        pipe.close()
                except (OSError, ValueError):
                    pass


def report_measured_audio(client, track: FreeTrack, measured: dict, guid: str) -> dict:
    """Send one current web-report serialization of actual completed PCM.

    The current official serializer fixes Fversion=1 across its audio backends.
    No native/SDK performance fields, device signatures or medal condition reports
    are invented here. HTTP acceptance alone never establishes listening credit.
    """
    if not isinstance(track, FreeTrack) or not isinstance(measured, dict):
        raise AudioHTTPError("缺少实际音频处理结果，未发送统计")
    samples, rate = measured.get("decoded_samples"), measured.get("sample_rate")
    elapsed = measured.get("elapsed_seconds")
    if (measured.get("ended") is not True or measured.get("decoder") != "ffmpeg-pipe"
            or measured.get("_report_attempted") is True
            or type(samples) is not int or samples <= 0 or rate != 48_000
            or type(elapsed) not in (int, float) or not math.isfinite(elapsed)
            or elapsed + .002 < samples / rate or abs(samples / rate - track.seconds) > 2
            or measured.get("processed_seconds") != samples / rate
            or not isinstance(guid, str) or not re.fullmatch(r"[0-9]{1,24}", guid)):
        raise AudioHTTPError("音频采样、时长或完整结束未确认，未发送统计")
    params = {"Count": 1, "Fqq": str(client.uin), "Fguid": guid,
              "Ffromtag1": 10050, "Ffromtag2": track.song_id, "Fsong_id": track.song_id,
              "Fplay_time": samples // rate, "Fstart_time": int(time.time()),
              "Ftype": 3 if track.mid and track.song_type == 0 else 1,
              "Fversion": 1, "Fid1": 0}
    url = "https://stat6.y.qq.com/pc/fcgi-bin/cgi_music_webreport.fcg?" + urlencode(params)
    request = urllib.request.Request(url, headers={
        "User-Agent": "MultiPlatformToolkit/HTTP-audio-research",
        "Referer": "https://y.qq.com/", "Cookie": client.cookie})
    try:
        measured["_report_attempted"] = True
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
            if response.status not in (200, 204):
                raise ValueError
            response.read(8192)
            status = response.status
    except Exception:
        raise AudioHTTPError("实际音频统计 HTTP 请求未确认，未重试或上报任务完成") from None
    return {"reported": True, "http_status": status,
            "reported_seconds": samples // rate, "task_verified": False}
