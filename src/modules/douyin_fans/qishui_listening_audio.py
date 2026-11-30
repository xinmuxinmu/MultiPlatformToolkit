"""Measured, obligatorily silent PCM output in a disposable Windows process.

Input is raw signed 16-bit little-endian, 44,100 Hz, two-channel PCM.  This
module knows no accounts, media keys, URLs or task-reporting endpoints.  It
never writes media files, launches a client, or equates a catalogue duration
with listening.  A completed result requires both device samples and elapsed
monotonic time.  The child has its own verified muted CoreAudio session.
"""
from __future__ import annotations

import atexit
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import weakref

__all__ = ["PlaybackError", "start_playback"]

SAMPLE_RATE = 44100
CHANNELS = 2
SAMPLE_BYTES = 2
FRAME_BYTES = CHANNELS * SAMPLE_BYTES
BYTES_PER_SECOND = SAMPLE_RATE * FRAME_BYTES
MAX_SECONDS = 600
MAX_PCM_BYTES = MAX_SECONDS * BYTES_PER_SECOND
_CREATE_NO_WINDOW = 0x08000000
_MAX_EVENT_BYTES = 2048
_ERRORS = frozenset({
    "", "invalid_pcm", "windows_audio_unavailable", "worker_start_failed",
    "worker_lifetime_guard_failed", "worker_input_failed", "worker_exited",
    "worker_protocol_invalid", "playback_cancelled", "playback_start_timeout",
    "playback_timeout", "audio_mute_failed", "audio_mute_not_verified",
    "audio_output_open_failed", "audio_prepare_failed", "audio_start_failed",
    "audio_position_failed", "audio_position_units_unknown",
    "audio_position_invalid", "audio_output_timed_out",
    "audio_completion_unconfirmed", "audio_cleanup_failed", "audio_worker_failed",
})
_ACTIVE = weakref.WeakSet()


class PlaybackError(RuntimeError):
    """A fixed, non-sensitive error code; never native error text."""


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _validate_pcm(pcm, expected_seconds):
    if (type(pcm) is not bytes or not pcm or len(pcm) > MAX_PCM_BYTES
            or len(pcm) % FRAME_BYTES or not _finite(expected_seconds)
            or not 0 < expected_seconds <= MAX_SECONDS):
        raise PlaybackError("invalid_pcm")
    duration = len(pcm) / BYTES_PER_SECOND
    if abs(duration - expected_seconds) > 0.2:
        raise PlaybackError("invalid_pcm")
    return duration


def _is_windows():
    return os.name == "nt"


def _worker_environment():
    # Do not pass API credentials or the caller's arbitrary Python startup
    # configuration into the audio-only process.  DLL loading needs SystemRoot.
    allowed = {"systemroot", "windir", "systemdrive", "temp", "tmp"}
    environment = {key: value for key, value in os.environ.items() if key.lower() in allowed}
    environment.update(PYTHONPATH=str(Path(__file__).resolve().parents[2]),
                       PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1")
    return environment


class _JobGuard:
    def __init__(self, kernel, handle):
        self.kernel, self.handle = kernel, handle

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _attach_kill_job(process):
    """Windows kills the audio child even if its parent exits unexpectedly."""
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                    ("flags", wintypes.DWORD), ("minimum_working_set", ctypes.c_size_t),
                    ("maximum_working_set", ctypes.c_size_t),
                    ("active_process_limit", wintypes.DWORD), ("affinity", ctypes.c_size_t),
                    ("priority_class", wintypes.DWORD), ("scheduling_class", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("basic", BasicLimits), ("io", IoCounters),
                    ("process_memory_limit", ctypes.c_size_t),
                    ("job_memory_limit", ctypes.c_size_t),
                    ("peak_process_memory", ctypes.c_size_t),
                    ("peak_job_memory", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                               ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise PlaybackError("worker_lifetime_guard_failed")
    guard = _JobGuard(kernel, handle)
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            or not kernel.AssignProcessToJobObject(handle, int(process._handle))):
        guard.close()
        raise PlaybackError("worker_lifetime_guard_failed")
    return guard


def _failure(error, started_at=None):
    return {"complete": False, "started_at": started_at,
            "ended_at": time.time() if started_at is not None else None,
            "elapsed_seconds": 0.0, "rendered_seconds": 0.0,
            "muted": started_at is not None,
            "volume": 0.0 if started_at is not None else None,
            "error": error if error in _ERRORS else "audio_worker_failed"}


def _complete_measurements(duration, elapsed, rendered):
    tolerance = min(0.2, duration * 0.02)
    return (0 <= rendered <= duration + tolerance and rendered >= duration - tolerance
            and elapsed >= duration - min(0.5, duration * 0.02)
            and elapsed <= duration + 10)


class _PlaybackHandle:
    def __init__(self, process, guard, pcm, duration):
        self._process, self._guard, self._duration = process, guard, duration
        self._condition = threading.Condition()
        self._cleanup_lock = threading.Lock()
        self._closed = False
        self._started_at = None
        self._result = None
        self._deadline = time.monotonic() + duration + 20
        self._threads = [
            threading.Thread(target=self._feed, args=(pcm,), daemon=True, name="qishui-audio-input"),
            threading.Thread(target=self._read, daemon=True, name="qishui-audio-result"),
            threading.Thread(target=self._watchdog, daemon=True, name="qishui-audio-deadline"),
        ]
        _ACTIVE.add(self)
        for thread in self._threads:
            thread.start()

    def _feed(self, pcm):
        try:
            view = memoryview(pcm)
            while view:
                written = self._process.stdin.write(view[:65536])
                if not written:
                    raise OSError
                view = view[written:]
        except Exception:
            self._abort("worker_input_failed")
        finally:
            try:
                self._process.stdin.close()
            except (OSError, ValueError):
                pass

    def _accept(self, value):
        if not isinstance(value, dict):
            raise PlaybackError("worker_protocol_invalid")
        with self._condition:
            if self._result is not None:
                return
            if value.get("event") == "started":
                if (set(value) != {"event", "started_at", "muted", "volume"}
                        or self._started_at is not None or not _finite(value["started_at"])
                        or value["started_at"] <= 0 or value["muted"] is not True
                        or not _finite(value["volume"]) or value["volume"] != 0):
                    raise PlaybackError("worker_protocol_invalid")
                self._started_at = float(value["started_at"])
            elif value.get("event") == "result":
                fields = {"complete", "started_at", "ended_at", "elapsed_seconds",
                          "rendered_seconds", "muted", "volume", "error"}
                if set(value) != fields | {"event"} or type(value["complete"]) is not bool:
                    raise PlaybackError("worker_protocol_invalid")
                if (value["error"] not in _ERRORS or value["started_at"] != self._started_at
                        or any(not _finite(value[key]) or value[key] < 0
                               for key in ("elapsed_seconds", "rendered_seconds"))):
                    raise PlaybackError("worker_protocol_invalid")
                if self._started_at is None:
                    if (value["complete"] or value["ended_at"] is not None
                            or value["muted"] is not False or value["volume"] is not None
                            or value["elapsed_seconds"] or value["rendered_seconds"]):
                        raise PlaybackError("worker_protocol_invalid")
                elif (not _finite(value["ended_at"])
                      or value["ended_at"] < self._started_at
                      or value["muted"] is not True or not _finite(value["volume"])
                      or value["volume"] != 0):
                    raise PlaybackError("worker_protocol_invalid")
                if value["complete"] and (value["error"] or not _complete_measurements(
                        self._duration, value["elapsed_seconds"], value["rendered_seconds"])):
                    raise PlaybackError("worker_protocol_invalid")
                if not value["complete"] and not value["error"]:
                    raise PlaybackError("worker_protocol_invalid")
                self._result = {key: value[key] for key in fields}
            else:
                raise PlaybackError("worker_protocol_invalid")
            self._condition.notify_all()

    def _read(self):
        try:
            for _ in range(3):
                line = self._process.stdout.readline(_MAX_EVENT_BYTES + 1)
                if not line:
                    break
                if len(line) > _MAX_EVENT_BYTES or not line.endswith(b"\n"):
                    raise PlaybackError("worker_protocol_invalid")
                self._accept(json.loads(line.decode("utf-8")))
                with self._condition:
                    if self._result is not None:
                        break
            with self._condition:
                missing = self._result is None
            if missing:
                self._abort("worker_exited")
        except Exception:
            self._abort("worker_protocol_invalid")
        finally:
            self._shutdown()

    def _watchdog(self):
        with self._condition:
            while self._result is None:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(min(remaining, 0.5))
            overdue = self._result is None
        if overdue:
            self._abort("playback_timeout")

    def _shutdown(self):
        with self._cleanup_lock:
            if self._closed:
                return
            try:
                if self._process.poll() is None:
                    self._process.terminate()
                self._process.wait(timeout=1)
            except Exception:
                try:
                    self._process.kill()
                    self._process.wait(timeout=2)
                except Exception:
                    pass
            finally:
                self._guard.close()
                for stream in (self._process.stdin, self._process.stdout):
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
                _ACTIVE.discard(self)
                self._closed = True

    def _abort(self, error):
        with self._condition:
            if self._result is None:
                self._result = _failure(error, self._started_at)
                self._condition.notify_all()
        self._shutdown()

    def wait_started(self, timeout=10):
        if not _finite(timeout) or timeout <= 0:
            self._abort("playback_start_timeout")
            raise PlaybackError("playback_start_timeout")
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._started_at is None and self._result is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(min(remaining, 0.1))
            started = self._started_at
            error = self._result["error"] if self._result else "playback_start_timeout"
        if started is None:
            self._abort(error)
            raise PlaybackError(error)
        return {"started_at": started}

    def wait(self, cancel_event=None, timeout=None):
        if timeout is not None and (not _finite(timeout) or timeout < 0):
            self._abort("playback_timeout")
            with self._condition:
                return dict(self._result)
        deadline = None if timeout is None else time.monotonic() + max(0, timeout)
        while True:
            if cancel_event is not None:
                try:
                    cancelled = cancel_event.is_set()
                except Exception:
                    cancelled = True
                if cancelled:
                    self._abort("playback_cancelled")
            with self._condition:
                if self._result is not None:
                    result = dict(self._result)
                    break
                timed_out = deadline is not None and time.monotonic() >= deadline
                if not timed_out:
                    self._condition.wait(0.05)
            if timed_out:
                self._abort("playback_timeout")
        self._shutdown()
        return result

    def stop(self):
        self._abort("playback_cancelled")


def start_playback(pcm: bytes, *, expected_seconds: float):
    """Start one bounded silent PCM render; no network or reporting occurs here.

    Keep the handle and call ``wait`` or ``stop``.  A watchdog and a Windows
    kill-on-close job also bound the child's lifetime if the caller fails.
    ``wait_started`` reports a wall-clock timestamp only after device write.
    """
    duration = _validate_pcm(pcm, expected_seconds)
    if not _is_windows():
        raise PlaybackError("windows_audio_unavailable")
    if getattr(sys, "frozen", False):
        # A bundled desktop executable is not a Python worker interpreter.
        raise PlaybackError("worker_start_failed")
    process = None
    guard = None
    try:
        process = subprocess.Popen(
            [sys.executable, "-B", "-S", "-m",
             "modules.douyin_fans.qishui_listening_audio", "--worker",
             "--expected-seconds", repr(float(expected_seconds))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, close_fds=True, creationflags=_CREATE_NO_WINDOW,
            env=_worker_environment())
        guard = _attach_kill_job(process)
        return _PlaybackHandle(process, guard, pcm, duration)
    except Exception as exc:
        if process is not None:
            try:
                process.kill()
                process.wait(timeout=2)
            except Exception:
                pass
            for stream in (process.stdin, process.stdout):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
        if guard is not None:
            guard.close()
        code = str(exc) if isinstance(exc, PlaybackError) else "worker_start_failed"
        raise PlaybackError(code if code in _ERRORS else "worker_start_failed") from None


class _ProcessMute:
    """Own and repeatedly verify the current process's default audio sessions."""
    def __init__(self):
        import ctypes
        import uuid
        self._ctypes = ctypes
        self._interfaces, self._volumes = [], []
        self._initialized = False

        class Guid(ctypes.Structure):
            _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16),
                        ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]
        self._Guid = Guid
        guid = lambda value: Guid.from_buffer_copy(uuid.UUID(value).bytes_le)
        self._ole = ctypes.OleDLL("ole32")
        self._ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._ole.CoInitializeEx.restype = ctypes.c_long
        self._ole.CoCreateInstance.argtypes = [ctypes.POINTER(Guid), ctypes.c_void_p,
                                               ctypes.c_uint32, ctypes.POINTER(Guid),
                                               ctypes.POINTER(ctypes.c_void_p)]
        self._ole.CoCreateInstance.restype = ctypes.c_long
        self._ole.CoUninitialize.argtypes = []
        self._ole.CoUninitialize.restype = None
        try:
            self._check(self._ole.CoInitializeEx(None, 0))
            self._initialized = True
            enumerator = ctypes.c_void_p()
            self._check(self._ole.CoCreateInstance(
                ctypes.byref(guid("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 23,
                ctypes.byref(guid("A95664D2-9614-4F35-A746-DE8DB63617E6")),
                ctypes.byref(enumerator)))
            self._interfaces.append(enumerator)
            manager_iid = guid("BFA971F1-4D5E-40BB-935E-967039BFBEE4")
            for role in (0, 1, 2):
                device, manager, volume = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
                self._check(self._call(enumerator, 4,
                    (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)),
                    0, role, ctypes.byref(device)))
                self._interfaces.append(device)
                self._check(self._call(device, 3,
                    (ctypes.POINTER(Guid), ctypes.c_uint32, ctypes.c_void_p,
                     ctypes.POINTER(ctypes.c_void_p)),
                    ctypes.byref(manager_iid), 23, None, ctypes.byref(manager)))
                self._interfaces.append(manager)
                self._check(self._call(manager, 4,
                    (ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)),
                    None, 0, ctypes.byref(volume)))
                self._interfaces.append(volume)
                self._volumes.append(volume)
            self.enforce()
        except Exception:
            self.close()
            raise PlaybackError("audio_mute_failed") from None

    def _check(self, result):
        if result < 0:
            raise PlaybackError("audio_mute_failed")

    def _call(self, obj, index, types, *arguments):
        ctypes = self._ctypes
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        function = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[index])
        return function(obj, *arguments)

    def enforce(self):
        ctypes = self._ctypes
        if len(self._volumes) != 3:
            raise PlaybackError("audio_mute_not_verified")
        for volume in self._volumes:
            self._check(self._call(volume, 3, (ctypes.c_float, ctypes.c_void_p), 0.0, None))
            self._check(self._call(volume, 5, (ctypes.c_int, ctypes.c_void_p), 1, None))
            muted, level = ctypes.c_int(), ctypes.c_float()
            self._check(self._call(volume, 6, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(muted)))
            self._check(self._call(volume, 4, (ctypes.POINTER(ctypes.c_float),), ctypes.byref(level)))
            if muted.value != 1 or level.value != 0.0:
                raise PlaybackError("audio_mute_not_verified")

    def close(self):
        for interface in reversed(self._interfaces):
            if interface.value:
                self._call(interface, 2, ())
        self._interfaces.clear()
        self._volumes.clear()
        if self._initialized:
            self._ole.CoUninitialize()
            self._initialized = False


class _WaveOut:
    def __init__(self, pcm):
        import ctypes
        self._ctypes = ctypes
        class Format(ctypes.Structure):
            _pack_ = 2
            _fields_ = [("format", ctypes.c_uint16), ("channels", ctypes.c_uint16),
                        ("sample_rate", ctypes.c_uint32), ("byte_rate", ctypes.c_uint32),
                        ("block", ctypes.c_uint16), ("bits", ctypes.c_uint16),
                        ("extra", ctypes.c_uint16)]
        class Header(ctypes.Structure):
            _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_uint32),
                        ("recorded", ctypes.c_uint32), ("user", ctypes.c_size_t),
                        ("flags", ctypes.c_uint32), ("loops", ctypes.c_uint32),
                        ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]
        class Position(ctypes.Structure):
            _fields_ = [("kind", ctypes.c_uint32), ("data", ctypes.c_ubyte * 8)]
        self._Position = Position
        self._handle = ctypes.c_void_p()
        self._prepared = False
        self._data = ctypes.create_string_buffer(pcm)
        self._header = Header(ctypes.cast(self._data, ctypes.c_void_p), len(pcm), 0, 0, 0, 0, None, 0)
        self._api = ctypes.WinDLL("winmm")
        self._api.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32,
            ctypes.POINTER(Format), ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint32]
        for name in ("waveOutPrepareHeader", "waveOutWrite", "waveOutUnprepareHeader"):
            getattr(self._api, name).argtypes = [ctypes.c_void_p, ctypes.POINTER(Header), ctypes.c_uint32]
        self._api.waveOutGetPosition.argtypes = [ctypes.c_void_p, ctypes.POINTER(Position), ctypes.c_uint32]
        for name in ("waveOutReset", "waveOutClose"):
            getattr(self._api, name).argtypes = [ctypes.c_void_p]
        for name in ("waveOutOpen", "waveOutPrepareHeader", "waveOutWrite",
                     "waveOutUnprepareHeader", "waveOutGetPosition", "waveOutReset", "waveOutClose"):
            getattr(self._api, name).restype = ctypes.c_uint32
        fmt = Format(1, CHANNELS, SAMPLE_RATE, BYTES_PER_SECOND, FRAME_BYTES, SAMPLE_BYTES * 8, 0)
        if (self._api.waveOutOpen(ctypes.byref(self._handle), 0xffffffff, ctypes.byref(fmt), 0, 0, 0)
                or not self._handle.value):
            raise PlaybackError("audio_output_open_failed")
        try:
            if self._api.waveOutPrepareHeader(self._handle, ctypes.byref(self._header), ctypes.sizeof(self._header)):
                raise PlaybackError("audio_prepare_failed")
            self._prepared = True
        except Exception:
            self.close()
            raise

    def start(self):
        if self._api.waveOutWrite(self._handle, self._ctypes.byref(self._header),
                                  self._ctypes.sizeof(self._header)):
            raise PlaybackError("audio_start_failed")

    def position(self):
        ctypes = self._ctypes
        value = self._Position()
        value.kind = 2  # TIME_SAMPLES; accept only documented fallback units.
        if self._api.waveOutGetPosition(self._handle, ctypes.byref(value), ctypes.sizeof(value)):
            raise PlaybackError("audio_position_failed")
        number = int.from_bytes(bytes(value.data)[:4], "little")
        scale = {2: SAMPLE_RATE, 1: 1000, 4: BYTES_PER_SECOND}.get(value.kind)
        if scale is None:
            raise PlaybackError("audio_position_units_unknown")
        return number / scale, bool(self._header.flags & 1)

    def close(self):
        if not self._handle.value:
            return
        ctypes, api = self._ctypes, self._api
        errors = [api.waveOutReset(self._handle)]
        if self._prepared:
            errors.append(api.waveOutUnprepareHeader(self._handle, ctypes.byref(self._header),
                                                     ctypes.sizeof(self._header)))
        errors.append(api.waveOutClose(self._handle))
        self._handle = ctypes.c_void_p()
        if any(errors):
            raise PlaybackError("audio_cleanup_failed")


def _play_worker(pcm, duration, emit):
    mute = output = None
    started_at = started_mono = None
    result = None
    try:
        mute = _ProcessMute()
        output = _WaveOut(pcm)
        mute.enforce()
        output.start()
        started_mono, started_at = time.monotonic(), time.time()
        emit({"event": "started", "started_at": started_at, "muted": True, "volume": 0.0})
        rendered = 0.0
        while True:
            mute.enforce()
            seconds, done = output.position()
            if not _finite(seconds) or not 0 <= seconds <= duration + 0.2:
                raise PlaybackError("audio_position_invalid")
            rendered = max(rendered, seconds)
            elapsed = time.monotonic() - started_mono
            if done:
                complete = _complete_measurements(duration, elapsed, rendered)
                result = {"complete": complete, "started_at": started_at,
                          "ended_at": time.time(), "elapsed_seconds": elapsed,
                          "rendered_seconds": min(rendered, duration),
                          "muted": True, "volume": 0.0,
                          "error": "" if complete else "audio_completion_unconfirmed"}
                break
            if elapsed > duration + 10:
                raise PlaybackError("audio_output_timed_out")
            time.sleep(0.05)
    except Exception as exc:
        result = _failure(str(exc) if isinstance(exc, PlaybackError) else "audio_worker_failed", started_at)
    finally:
        # Keep the verified mute alive through reset/unprepare/close.
        try:
            if output is not None:
                output.close()
        except Exception:
            result = _failure("audio_cleanup_failed", started_at)
        finally:
            if mute is not None:
                try:
                    mute.close()
                except Exception:
                    result = _failure("audio_cleanup_failed", started_at)
    return result


def _emit(value):
    sys.stdout.write(json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n")
    sys.stdout.flush()


def _worker_main(expected_seconds):
    try:
        if not _is_windows():
            raise PlaybackError("windows_audio_unavailable")
        pcm = sys.stdin.buffer.read(MAX_PCM_BYTES + 1)
        duration = _validate_pcm(pcm, expected_seconds)
        result = _play_worker(pcm, duration, _emit)
    except Exception as exc:
        result = _failure(str(exc) if isinstance(exc, PlaybackError) else "audio_worker_failed")
    _emit({"event": "result", **result})
    return 0 if result["complete"] else 1


def _stop_active():
    for handle in list(_ACTIVE):
        try:
            handle.stop()
        except Exception:
            # Continue closing other guards; the OS also closes all job handles
            # on parent exit, which kills any still-running child.
            pass


atexit.register(_stop_active)

if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1:3] != ["--worker", "--expected-seconds"]:
        raise SystemExit(2)
    try:
        expected = float(sys.argv[3])
    except ValueError:
        raise SystemExit(2) from None
    raise SystemExit(_worker_main(expected))
