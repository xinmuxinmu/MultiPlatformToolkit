"""Drive the Android client as the listening executor, starting it when needed.

Comment and share tasks run over plain HTTP and need no client. Listening is the
exception: the media endpoints answer HTTP 200 with an empty body unless the
request carries the client's own ``X-Gorgon`` signature, which lives in a native
library. The client therefore has to play the track itself; this module only
makes that unattended.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

PACKAGE = "com.luna.music"
_ADB_CANDIDATES = (
    r"C:\Program Files\i4Tools9\files\adb\adb.exe",
    r"C:\Program Files\MuMuPlayer-12.0\shell\adb.exe",
)
_MANAGER_CANDIDATES = (
    r"D:\Program\MuMuPlayer\nx_main\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe",
    r"C:\Program Files\MuMuPlayer-12.0\shell\MuMuManager.exe",
)
_PORTS = ("16384", "7555", "5555")
_SHARE = "https://music.douyin.com/qishui/share/track?track_id={track_id}"
_SERIES = re.compile(r"[0-9A-Za-z.:_-]{1,64}")
_TIMEOUT = 25


class PlayerError(RuntimeError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _environment():
    return {**os.environ, "MSYS_NO_PATHCONV": "1", "MSYS2_ARG_CONV_EXCL": "*"}


def adb_binary():
    found = shutil.which("adb")
    if found:
        return found
    for candidate in _ADB_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return ""


def manager_binary():
    for candidate in _MANAGER_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return ""


def _run(executable, *args, timeout=_TIMEOUT):
    try:
        done = subprocess.run([executable, *args], capture_output=True, text=True,
                              timeout=timeout, encoding="utf-8", errors="replace",
                              env=_environment(),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout or ""


def _adb(serial, *args, timeout=_TIMEOUT):
    return _run(adb_binary(), "-s", serial, *args, timeout=timeout)


def device_online(serial):
    if not _SERIES.fullmatch(serial or ""):
        return False
    if _adb(serial, "get-state").strip() == "device":
        return True
    if serial.startswith(("127.0.0.1:", "localhost:")):
        _run(adb_binary(), "connect", serial)
        return _adb(serial, "get-state").strip() == "device"
    return False


def connect(serial):
    """Connect one adb endpoint; returns True when the device answers."""
    adb = adb_binary()
    if not adb:
        raise PlayerError("adb_unavailable")
    if serial.startswith("127.0.0.1:") or serial.startswith("localhost:"):
        _run(adb, "connect", serial)
    return device_online(serial)


def ensure_device(serial="", *, wait_seconds=150):
    """Return an online device, launching the emulator when nothing is running."""
    adb = adb_binary()
    if not adb:
        raise PlayerError("adb_unavailable")
    if serial and connect(serial):
        return serial
    for port in _PORTS:
        candidate = "127.0.0.1:" + port
        if connect(candidate):
            return candidate
    manager = manager_binary()
    if not manager:
        raise PlayerError("device_unavailable")
    _run(manager, "control", "-v", "0", "launch", timeout=60)
    deadline = time.monotonic() + max(30, wait_seconds)
    while time.monotonic() < deadline:
        for port in _PORTS:
            candidate = "127.0.0.1:" + port
            if connect(candidate):
                _adb(candidate, "shell", "input keyevent", "224")
                return candidate
        time.sleep(5)
    raise PlayerError("device_unavailable")


def silence(serial):
    """Mute the emulator so an unattended run stays quiet."""
    _adb(serial, "shell", "cmd media_session volume --stream 3 --set 0")


def now_playing(serial):
    dump = _adb(serial, "shell", "dumpsys media_session")
    playing = "PLAYING" in dump
    titles = [line.strip() for line in dump.splitlines() if "description=" in line]
    return playing, titles[0] if titles else ""


def is_target(serial, artist):
    playing, description = now_playing(serial)
    return playing and artist in description, description


def open_track(serial, track_id):
    """Open the official share page, then enter the client's own player."""
    _adb(serial, "shell", "input keyevent 4")
    time.sleep(1)
    _adb(serial, "shell", "am start -a android.intent.action.VIEW -d "
                          f"'{_SHARE.format(track_id=track_id)}' -p {PACKAGE}")
    time.sleep(7)
    _adb(serial, "shell", "input tap 288 961")
    time.sleep(6)
    _adb(serial, "shell", "input keyevent 4")
    time.sleep(2)


def keep_playing(serial, artist, track_id, *, attempts=3):
    """Make sure the client is actually playing that artist's track."""
    for _ in range(max(1, attempts)):
        matched, description = is_target(serial, artist)
        if matched:
            return True, description
        open_track(serial, track_id)
    matched, description = is_target(serial, artist)
    return matched, description


def play_until(serial, artist, track_id, counter, target, *, deadline_seconds=2400,
               stop=None, on_update=None):
    """Keep the client playing until the official counter reaches the target.

    ``counter`` returns ``(completed, total)`` from the official task service or
    ``None`` when a read fails; the loop never invents progress. ``stop`` is
    polled during every wait so a queued stop ends the loop promptly, and
    ``on_update`` publishes each observed counter without changing the media.
    """
    def stopped():
        return callable(stop) and stop() is True

    def wait(seconds):
        # Interruptible wait: a stop request must not be hidden inside sleep(90).
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if stopped():
                return True
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
        return stopped()

    def publish(completed, total, elapsed, *, ok=False, message="", was_stopped=False):
        if on_update is None:
            return
        try:
            on_update({"completed": completed, "total": total,
                       "elapsed_seconds": round(elapsed, 1), "ok": ok,
                       "stopped": was_stopped, "message": message})
        except Exception:
            pass

    ensure_device(serial)
    silence(serial)
    if stopped():
        publish(None, None, 0, message="已请求停止，未启动客户端播放。", was_stopped=True)
        return {"ok": False, "stopped": True, "completed": None, "total": None,
                "elapsed_seconds": 0, "message": "已请求停止，未启动客户端播放。"}
    started = time.monotonic()
    last = None
    while time.monotonic() - started < deadline_seconds:
        if stopped():
            message = "已请求停止，客户端播放已安全中断；未确认的时长不补报。"
            publish(last[0] if last else None, last[1] if last else None,
                    time.monotonic() - started, message=message, was_stopped=True)
            return {"ok": False, "stopped": True, "completed": last[0] if last else None,
                    "total": last[1] if last else None,
                    "elapsed_seconds": round(time.monotonic() - started, 1),
                    "message": message}
        matched, _ = keep_playing(serial, artist, track_id)
        if not matched:
            if wait(20):
                break
            continue
        seen = counter()
        if seen is not None:
            last = seen
            publish(seen[0], seen[1], time.monotonic() - started)
            if seen[0] >= min(target, seen[1]):
                elapsed = time.monotonic() - started
                publish(seen[0], seen[1], elapsed, ok=True,
                        message="官方听歌计数已达到目标。")
                return {"ok": True, "stopped": False, "completed": seen[0],
                        "total": seen[1], "elapsed_seconds": round(elapsed, 1)}
        if wait(90):
            break
    message = ("已请求停止，客户端播放已安全中断；未确认的时长不补报。" if stopped() else
               "客户端播放未在限定时间内达到官方目标。")
    elapsed = time.monotonic() - started
    publish(last[0] if last else None, last[1] if last else None, elapsed,
            message=message, was_stopped=stopped())
    return {"ok": False, "stopped": stopped(), "completed": last[0] if last else None,
            "total": last[1] if last else None,
            "elapsed_seconds": round(elapsed, 1), "message": message}
