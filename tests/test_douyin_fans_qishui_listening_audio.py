"""Synthetic audio lifecycle tests. No device, subprocess, network or media file."""
import io
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_listening_audio as audio

PCM = b"\x00\x01\x00\x02" * audio.SAMPLE_RATE
START = {"event": "started", "started_at": 100.0, "muted": True, "volume": 0.0}
RESULT = {"event": "result", "complete": True, "started_at": 100.0,
          "ended_at": 101.0, "elapsed_seconds": 1.0, "rendered_seconds": 1.0,
          "muted": True, "volume": 0.0, "error": ""}


def line(value):
    return json.dumps(value, separators=(",", ":")).encode() + b"\n"


class InputPipe(io.BytesIO):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def close(self):
        if not self.closed:
            self.owner.received = self.getvalue()
            self.owner.input_closed.set()
        super().close()


class OutputPipe:
    def __init__(self, owner, lines):
        self.owner = owner
        self.queue = queue.Queue()
        self.closed = False
        for item in lines:
            self.queue.put(item)

    def readline(self, limit):
        self.owner.input_closed.wait(1)
        return self.queue.get(timeout=2)[:limit]

    def close(self):
        if not self.closed:
            self.closed = True
            self.queue.put(b"")


class FakeProcess:
    def __init__(self, lines=()):
        self.received = None
        self.input_closed = threading.Event()
        self.stdin = InputPipe(self)
        self.stdout = OutputPipe(self, lines)
        self.returncode = None
        self.terminate = Mock(side_effect=self._terminate)
        self.kill = Mock(side_effect=self._terminate)
        self._handle = 42

    def _terminate(self):
        self.returncode = -1
        self.stdout.close()

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("synthetic", timeout)
        return self.returncode


class AudioParentTests(unittest.TestCase):
    def setUp(self):
        self.process = None
        self.handles = []
        self.guard = SimpleNamespace(close=Mock())
        self.addCleanup(self.stop_handles)

    def stop_handles(self):
        for handle in self.handles:
            handle.stop()
        for handle in self.handles:
            for thread in handle._threads:
                thread.join(timeout=1)
        self.assertTrue(all(not thread.is_alive() for handle in self.handles for thread in handle._threads))

    def start(self, lines=()):
        self.process = FakeProcess(lines)
        with (patch.object(audio, "_is_windows", return_value=True),
              patch.object(audio.subprocess, "Popen", return_value=self.process),
              patch.object(audio, "_attach_kill_job", return_value=self.guard)):
            handle = audio.start_playback(PCM, expected_seconds=1.0)
        self.handles.append(handle)
        return handle

    def test_invalid_pcm_and_expected_values_never_spawn(self):
        values = [(None, 1), (bytearray(PCM), 1), (b"", 1), (b"123", 1),
                  (PCM, True), (PCM, "1"), (PCM, float("nan")),
                  (PCM, float("inf")), (PCM, 0), (PCM, 601), (PCM, 1.21)]
        with patch.object(audio.subprocess, "Popen") as spawn:
            for pcm, expected in values:
                with self.subTest(expected=expected), self.assertRaisesRegex(audio.PlaybackError, "^invalid_pcm$"):
                    audio.start_playback(pcm, expected_seconds=expected)
            with patch.object(audio, "MAX_PCM_BYTES", 8), self.assertRaises(audio.PlaybackError):
                audio.start_playback(b"x" * 12, expected_seconds=0.0001)
        spawn.assert_not_called()

    def test_input_tolerance_is_not_used_as_measurement(self):
        self.assertEqual(audio._validate_pcm(PCM, 1.19), 1.0)
        self.assertTrue(audio._complete_measurements(1.0, 1.0, 1.0))
        self.assertFalse(audio._complete_measurements(1.0, 0.5, 1.0))
        self.assertFalse(audio._complete_measurements(1.0, 1.0, 0.5))
        self.assertFalse(audio._complete_measurements(1.0, 1.0, 1.1))

    def test_non_windows_fails_before_spawn(self):
        with (patch.object(audio, "_is_windows", return_value=False),
              patch.object(audio.subprocess, "Popen") as spawn,
              self.assertRaisesRegex(audio.PlaybackError, "^windows_audio_unavailable$")):
            audio.start_playback(PCM, expected_seconds=1)
        spawn.assert_not_called()

    def test_command_is_hidden_python_only_and_environment_excludes_secrets(self):
        process = FakeProcess()
        with (patch.object(audio, "_is_windows", return_value=True),
              patch.object(audio.subprocess, "Popen", return_value=process) as spawn,
              patch.object(audio, "_attach_kill_job", return_value=self.guard) as guard,
              patch.object(audio, "_PlaybackHandle", return_value="synthetic-handle") as handle,
              patch.dict(audio.os.environ, {"SystemRoot": "C:/Windows",
                         "SECRET_TOKEN": "DO_NOT_INHERIT", "PYTHONPATH": "arbitrary-startup"}, clear=True)):
            self.assertEqual(audio.start_playback(PCM, expected_seconds=1), "synthetic-handle")
        command = spawn.call_args.args[0]
        settings = spawn.call_args.kwargs
        self.assertEqual(command, [sys.executable, "-B", "-S", "-m",
            "modules.douyin_fans.qishui_listening_audio", "--worker", "--expected-seconds", "1.0"])
        self.assertEqual(settings["creationflags"], 0x08000000)
        self.assertEqual(settings["stderr"], subprocess.DEVNULL)
        self.assertEqual(settings["bufsize"], 0)
        self.assertTrue(settings["close_fds"])
        self.assertNotIn("SECRET_TOKEN", settings["env"])
        self.assertNotIn("arbitrary-startup", settings["env"].values())
        self.assertEqual({key.lower(): value for key, value in settings["env"].items()}["systemroot"], "C:/Windows")
        self.assertEqual(settings["env"]["PYTHONPATH"], str(Path(audio.__file__).resolve().parents[2]))
        guard.assert_called_once_with(process)
        handle.assert_called_once_with(process, self.guard, PCM, 1.0)
        process.stdin.close()
        process.stdout.close()

    def test_spawn_failure_has_fixed_error(self):
        with (patch.object(audio, "_is_windows", return_value=True),
              patch.object(audio.subprocess, "Popen", side_effect=OSError("PRIVATE_SYSTEM_TEXT")),
              self.assertRaisesRegex(audio.PlaybackError, "^worker_start_failed$")):
            audio.start_playback(PCM, expected_seconds=1)

    def test_frozen_desktop_executable_is_never_launched_as_worker(self):
        with (patch.object(audio, "_is_windows", return_value=True),
              patch.object(audio.sys, "frozen", True, create=True),
              patch.object(audio.subprocess, "Popen") as spawn,
              self.assertRaisesRegex(audio.PlaybackError, "^worker_start_failed$")):
            audio.start_playback(PCM, expected_seconds=1)
        spawn.assert_not_called()

    def test_failed_lifetime_guard_kills_before_pcm_is_sent(self):
        process = FakeProcess()
        with (patch.object(audio, "_is_windows", return_value=True),
              patch.object(audio.subprocess, "Popen", return_value=process),
              patch.object(audio, "_attach_kill_job", side_effect=audio.PlaybackError("worker_lifetime_guard_failed")),
              self.assertRaisesRegex(audio.PlaybackError, "^worker_lifetime_guard_failed$")):
            audio.start_playback(PCM, expected_seconds=1)
        process.kill.assert_called_once()
        self.assertEqual(process.received, b"")
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)

    def test_handle_initialization_failure_closes_job_and_kills_child(self):
        process = FakeProcess()
        with (patch.object(audio, "_is_windows", return_value=True),
              patch.object(audio.subprocess, "Popen", return_value=process),
              patch.object(audio, "_attach_kill_job", return_value=self.guard),
              patch.object(audio, "_PlaybackHandle", side_effect=RuntimeError("PRIVATE")),
              self.assertRaisesRegex(audio.PlaybackError, "^worker_start_failed$")):
            audio.start_playback(PCM, expected_seconds=1)
        process.kill.assert_called_once()
        self.guard.close.assert_called_once()

    def test_success_requires_started_and_measured_result(self):
        handle = self.start([line(START), line(RESULT)])
        self.assertEqual(handle.wait_started(timeout=1), {"started_at": 100.0})
        result = handle.wait(timeout=1)
        self.assertTrue(result["complete"])
        self.assertEqual(result["rendered_seconds"], 1.0)
        self.assertEqual(result["elapsed_seconds"], 1.0)
        self.assertTrue(result["muted"])
        self.assertEqual(result["volume"], 0.0)
        self.assertEqual(self.process.received, PCM)
        self.assertTrue(self.process.stdout.closed)
        handle.stop()
        self.assertEqual(handle.wait(), result)

    def test_explicit_stop_after_start_never_claims_duration(self):
        handle = self.start([line(START)])
        handle.wait_started(timeout=1)
        handle.stop()
        result = handle.wait()
        self.assertFalse(result["complete"])
        self.assertEqual(result["error"], "playback_cancelled")
        self.assertEqual(result["rendered_seconds"], 0.0)
        self.assertTrue(result["muted"])
        self.process.terminate.assert_called()

    def test_cancel_before_start_does_not_claim_mute(self):
        handle = self.start()
        cancel = threading.Event()
        cancel.set()
        result = handle.wait(cancel_event=cancel, timeout=1)
        self.assertEqual(result["error"], "playback_cancelled")
        self.assertIsNone(result["started_at"])
        self.assertFalse(result["muted"])
        self.assertIsNone(result["volume"])

    def test_wait_timeout_stops_and_reaps(self):
        handle = self.start()
        self.assertEqual(handle.wait(timeout=0)["error"], "playback_timeout")
        self.process.terminate.assert_called()
        self.guard.close.assert_called()

    def test_stop_escalates_to_kill_if_terminate_fails(self):
        handle = self.start()
        self.process.terminate.side_effect = OSError("PRIVATE")
        handle.stop()
        self.assertEqual(handle.wait()["error"], "playback_cancelled")
        self.process.kill.assert_called_once()
        self.guard.close.assert_called_once()

    def test_invalid_wait_timeout_still_stops_child(self):
        for timeout in ("bad", True, float("nan"), -1):
            with self.subTest(timeout=timeout):
                handle = self.start()
                self.assertEqual(handle.wait(timeout=timeout)["error"], "playback_timeout")
                self.process.terminate.assert_called()

    def test_wait_started_timeout_stops_and_raises_fixed_error(self):
        handle = self.start()
        with self.assertRaisesRegex(audio.PlaybackError, "^playback_start_timeout$"):
            handle.wait_started(timeout=0.01)
        self.assertFalse(handle.wait()["complete"])
        self.process.terminate.assert_called()

    def test_unexpected_eof_is_failure(self):
        handle = self.start([b""])
        self.assertEqual(handle.wait(timeout=1)["error"], "worker_exited")

    def test_malformed_oversized_and_private_protocol_fields_are_discarded(self):
        for bad in (b"PRIVATE_TOKEN_NOT_JSON\n", b"x" * (audio._MAX_EVENT_BYTES + 1),
                    line({**START, "private": "SECRET"}),
                    line({**START, "muted": False}), line({**START, "volume": 1}),
                    line({**START, "started_at": float("nan")})):
            with self.subTest(size=len(bad)):
                result = self.start([bad]).wait(timeout=1)
                self.assertEqual(result["error"], "worker_protocol_invalid")
                self.assertNotIn("PRIVATE", json.dumps(result))
                self.assertNotIn("SECRET", json.dumps(result))

    def test_catalogue_or_sample_duration_without_elapsed_is_not_completion(self):
        handle = self.start([line(START), line({**RESULT, "elapsed_seconds": 0.1})])
        self.assertEqual(handle.wait(timeout=1)["error"], "worker_protocol_invalid")
        handle = self.start([line(START), line({**RESULT, "rendered_seconds": 0.1})])
        self.assertEqual(handle.wait(timeout=1)["error"], "worker_protocol_invalid")

    def test_result_cannot_skip_start_or_change_its_timestamp(self):
        for events in ([line(RESULT)], [line(START), line({**RESULT, "started_at": 101})],
                       [line(START), line(START)]):
            self.assertEqual(self.start(events).wait(timeout=1)["error"], "worker_protocol_invalid")

    def test_pre_start_fixed_failure_is_allowed_without_silence_claim(self):
        result = {"event": "result", **audio._failure("audio_mute_not_verified")}
        handle = self.start([line(result)])
        with self.assertRaisesRegex(audio.PlaybackError, "^audio_mute_not_verified$"):
            handle.wait_started(timeout=1)
        self.assertEqual(handle.wait(), {key: value for key, value in result.items() if key != "event"})

    def test_watchdog_stops_an_abandoned_handle(self):
        handle = self.start()
        with handle._condition:
            handle._deadline = time.monotonic() - 1
            handle._condition.notify_all()
        self.assertEqual(handle.wait(timeout=1)["error"], "playback_timeout")
        self.process.terminate.assert_called()


class AudioWorkerTests(unittest.TestCase):
    def run_worker(self, *, positions=None, monotonic=None, mute_error=None, start_error=None, close_error=None):
        order, events = [], []
        mute = Mock()
        mute.enforce.side_effect = lambda: order.append("mute_verified")
        mute.close.side_effect = lambda: order.append("mute_closed")
        output = Mock()
        def start():
            order.append("device_written")
            if start_error:
                raise start_error
        output.start.side_effect = start
        output.position.side_effect = positions or [(1.0, True)]
        def close():
            order.append("device_closed")
            if close_error:
                raise close_error
        output.close.side_effect = close
        def make_mute():
            order.append("mute_created")
            if mute_error:
                raise mute_error
            return mute
        def make_output(pcm):
            self.assertIs(pcm, PCM)
            order.append("device_prepared")
            return output
        def emit(value):
            order.append("started_emitted")
            events.append(value)
        with (patch.object(audio, "_ProcessMute", side_effect=make_mute),
              patch.object(audio, "_WaveOut", side_effect=make_output),
              patch.object(audio.time, "monotonic", side_effect=monotonic or [10.0, 11.0]),
              patch.object(audio.time, "time", side_effect=[100.0, 101.0, 101.0]),
              patch.object(audio.time, "sleep") as sleep):
            result = audio._play_worker(PCM, 1.0, emit)
        return result, order, events, mute, output, sleep

    def test_device_write_is_after_mute_and_before_start_receipt(self):
        result, order, events, mute, output, sleep = self.run_worker()
        self.assertTrue(result["complete"])
        self.assertEqual(order[:5], ["mute_created", "device_prepared", "mute_verified",
                                    "device_written", "started_emitted"])
        self.assertEqual(order[-2:], ["device_closed", "mute_closed"])
        self.assertEqual(events, [START])
        self.assertEqual(result["rendered_seconds"], 1.0)
        self.assertEqual(result["elapsed_seconds"], 1.0)
        self.assertEqual(mute.enforce.call_count, 2)
        sleep.assert_not_called()

    def test_reverifies_mute_while_measuring_device_position(self):
        result, order, events, mute, output, sleep = self.run_worker(
            positions=[(0.3, False), (1.0, True)], monotonic=[10.0, 10.3, 11.0])
        self.assertTrue(result["complete"])
        self.assertEqual(mute.enforce.call_count, 3)
        self.assertEqual(output.position.call_count, 2)
        sleep.assert_called_once_with(0.05)

    def test_mute_failure_never_opens_device_or_emits_start(self):
        result, order, events, *_ = self.run_worker(mute_error=audio.PlaybackError("audio_mute_not_verified"))
        self.assertEqual(result["error"], "audio_mute_not_verified")
        self.assertFalse(result["muted"])
        self.assertEqual(order, ["mute_created"])
        self.assertEqual(events, [])

    def test_device_write_failure_emits_no_started_or_duration(self):
        result, order, events, *_ = self.run_worker(start_error=audio.PlaybackError("audio_start_failed"))
        self.assertEqual(result["error"], "audio_start_failed")
        self.assertIsNone(result["started_at"])
        self.assertEqual(events, [])
        self.assertEqual(order[-2:], ["device_closed", "mute_closed"])

    def test_device_done_too_soon_does_not_credit_catalogue_duration(self):
        result, *_ = self.run_worker(monotonic=[10.0, 10.1])
        self.assertFalse(result["complete"])
        self.assertEqual(result["error"], "audio_completion_unconfirmed")
        self.assertAlmostEqual(result["elapsed_seconds"], 0.1)

    def test_impossible_device_position_is_fixed_failure(self):
        for position in (float("nan"), -1, 2):
            with self.subTest(position=position):
                result, *_ = self.run_worker(positions=[(position, True)])
                self.assertEqual(result["error"], "audio_position_invalid")
                self.assertEqual(result["rendered_seconds"], 0.0)

    def test_device_timeout_closes_output_and_mute(self):
        result, order, *_ = self.run_worker(positions=[(0.5, False)], monotonic=[10, 22])
        self.assertEqual(result["error"], "audio_output_timed_out")
        self.assertEqual(order[-2:], ["device_closed", "mute_closed"])

    def test_cleanup_failure_overrides_completion(self):
        result, order, *_ = self.run_worker(close_error=OSError("PRIVATE"))
        self.assertFalse(result["complete"])
        self.assertEqual(result["error"], "audio_cleanup_failed")
        self.assertEqual(order[-1], "mute_closed")
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_unexpected_native_error_text_is_never_returned(self):
        result, *_ = self.run_worker(start_error=OSError("PRIVATE_NATIVE_TEXT"))
        self.assertEqual(result["error"], "audio_worker_failed")
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_worker_rejects_oversized_input_before_native_initialization(self):
        fake_stdin = SimpleNamespace(buffer=io.BytesIO(b"x" * 12))
        with (patch.object(audio, "_is_windows", return_value=True),
              patch.object(audio, "MAX_PCM_BYTES", 8), patch.object(audio.sys, "stdin", fake_stdin),
              patch.object(audio, "_play_worker") as play, patch.object(audio, "_emit") as emit):
            self.assertEqual(audio._worker_main(1), 1)
        play.assert_not_called()
        self.assertEqual(emit.call_args.args[0]["error"], "invalid_pcm")


class NativeApiMockTests(unittest.TestCase):
    def test_windows_job_enforces_kill_on_close_before_assignment(self):
        import ctypes
        observed = []
        def set_limits(handle, kind, pointer, size):
            observed.append((handle, kind, pointer._obj.basic.flags, size))
            return True
        kernel = SimpleNamespace(
            CreateJobObjectW=Mock(return_value=123), SetInformationJobObject=Mock(side_effect=set_limits),
            AssignProcessToJobObject=Mock(return_value=True), CloseHandle=Mock(return_value=True))
        with patch.object(ctypes, "WinDLL", return_value=kernel, create=True):
            guard = audio._attach_kill_job(SimpleNamespace(_handle=42))
        self.assertEqual(observed[0][:3], (123, 9, 0x2000))
        kernel.AssignProcessToJobObject.assert_called_once_with(123, 42)
        guard.close()
        guard.close()
        kernel.CloseHandle.assert_called_once_with(123)

    def test_failed_windows_job_assignment_closes_guard(self):
        import ctypes
        kernel = SimpleNamespace(
            CreateJobObjectW=Mock(return_value=123), SetInformationJobObject=Mock(return_value=True),
            AssignProcessToJobObject=Mock(return_value=False), CloseHandle=Mock(return_value=True))
        with (patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
              self.assertRaisesRegex(audio.PlaybackError, "^worker_lifetime_guard_failed$")):
            audio._attach_kill_job(SimpleNamespace(_handle=42))
        kernel.CloseHandle.assert_called_once_with(123)

    def wave_api(self, *, units=2, amount=audio.SAMPLE_RATE, position_error=0):
        state = {}
        def open_device(pointer, device, fmt, *_):
            pointer._obj.value = 8
            value = fmt._obj
            state["format"] = (value.format, value.channels, value.sample_rate,
                               value.byte_rate, value.block, value.bits)
            state["device"] = device
            return 0
        def prepare(handle, pointer, size):
            state["header"] = pointer._obj
            return 0
        def position(handle, pointer, size):
            value = pointer._obj
            value.kind = units
            for index, byte in enumerate(amount.to_bytes(4, "little")):
                value.data[index] = byte
            state["header"].flags |= 1
            return position_error
        api = SimpleNamespace(
            waveOutOpen=Mock(side_effect=open_device), waveOutPrepareHeader=Mock(side_effect=prepare),
            waveOutWrite=Mock(return_value=0), waveOutGetPosition=Mock(side_effect=position),
            waveOutReset=Mock(return_value=0), waveOutUnprepareHeader=Mock(return_value=0),
            waveOutClose=Mock(return_value=0))
        return api, state

    def test_wave_api_uses_exact_raw_pcm_format_and_device_position(self):
        import ctypes
        api, state = self.wave_api()
        with patch.object(ctypes, "WinDLL", return_value=api, create=True):
            output = audio._WaveOut(PCM)
        self.assertEqual(state["format"], (1, 2, 44100, 176400, 4, 16))
        self.assertEqual(state["device"], 0xffffffff)
        output.start()
        self.assertEqual(output.position(), (1.0, True))
        output.close()
        output.close()
        api.waveOutReset.assert_called_once()
        api.waveOutUnprepareHeader.assert_called_once()
        api.waveOutClose.assert_called_once()

    def test_wave_api_accepts_only_documented_position_units(self):
        import ctypes
        for units, amount in ((1, 1000), (4, audio.BYTES_PER_SECOND), (99, 1)):
            with self.subTest(units=units):
                api, _ = self.wave_api(units=units, amount=amount)
                with patch.object(ctypes, "WinDLL", return_value=api, create=True):
                    output = audio._WaveOut(PCM)
                try:
                    if units == 99:
                        with self.assertRaisesRegex(audio.PlaybackError, "^audio_position_units_unknown$"):
                            output.position()
                    else:
                        self.assertEqual(output.position(), (1.0, True))
                finally:
                    output.close()

    def test_wave_api_failure_still_resets_and_closes(self):
        import ctypes
        api, _ = self.wave_api(position_error=1)
        with patch.object(ctypes, "WinDLL", return_value=api, create=True):
            output = audio._WaveOut(PCM)
        with self.assertRaisesRegex(audio.PlaybackError, "^audio_position_failed$"):
            output.position()
        output.close()
        api.waveOutReset.assert_called_once()
        api.waveOutClose.assert_called_once()

    def test_process_mute_sets_and_reads_zero_volume_for_all_three_roles(self):
        import ctypes
        mute = object.__new__(audio._ProcessMute)
        mute._ctypes = ctypes
        mute._volumes = [ctypes.c_void_p(number) for number in (1, 2, 3)]
        def call(volume, index, types, *args):
            if index == 6:
                args[0]._obj.value = 1
            if index == 4:
                args[0]._obj.value = 0.0
            return 0
        mute._call = Mock(side_effect=call)
        mute.enforce()
        self.assertEqual(mute._call.call_count, 12)
        self.assertEqual([item.args[1] for item in mute._call.call_args_list], [3, 5, 6, 4] * 3)
        for call_value in mute._call.call_args_list:
            if call_value.args[1] == 3:
                self.assertEqual(call_value.args[3:], (0.0, None))
            elif call_value.args[1] == 5:
                self.assertEqual(call_value.args[3:], (1, None))

    def test_mute_readback_must_confirm_both_muted_and_exact_zero(self):
        import ctypes
        for is_muted, volume in ((0, 0.0), (1, 0.1), (1, float("nan"))):
            with self.subTest(is_muted=is_muted, volume=volume):
                mute = object.__new__(audio._ProcessMute)
                mute._ctypes = ctypes
                mute._volumes = [ctypes.c_void_p(number) for number in (1, 2, 3)]
                def call(obj, index, types, *args):
                    if index == 6:
                        args[0]._obj.value = is_muted
                    if index == 4:
                        args[0]._obj.value = volume
                    return 0
                mute._call = call
                with self.assertRaisesRegex(audio.PlaybackError, "^audio_mute_not_verified$"):
                    mute.enforce()


if __name__ == "__main__":
    unittest.main()
