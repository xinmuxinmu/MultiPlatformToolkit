"""No account access: metadata, credential scoping and actual PCM consumption."""
import io
from pathlib import Path
import shutil
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch
import wave
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import http_audio as audio


MID = "002R5Tpd1uHDSM"
SINGER = "002QQzkl3o3nx1"
TRACK = audio.FreeTrack(201668266, MID, 210, SINGER)


class MetadataTests(unittest.TestCase):
    def test_only_explicit_free_matching_singer_and_bounded_track_is_selected(self):
        song = {"id": TRACK.song_id, "mid": MID, "interval": 210, "type": 0,
                "singer": [{"mid": SINGER}], "pay": {"pay_play": 0}}
        variants = [song, {**song, "pay": {}}, {**song, "pay": {"pay_play": 1}},
                    {**song, "pay": {"pay_play": False}},
                    {**song, "singer": [{"mid": "another-singer"}]},
                    {**song, "interval": 601}, {**song, "singer": 1}]
        client = Mock()
        client._medal_call.return_value = (0, {"List": variants})
        self.assertEqual(audio.free_tracks(client, SINGER, count=20), [TRACK])
        client._medal_call.assert_called_once_with(
            "music.UnifiedHomepage.UnifiedHomepageSrv", "GetSongList",
            {"SingerMid": SINGER, "TabID": "song_sing", "Order": 1, "PageSize": 20})

    def test_old_songinfo_wrapper_is_not_the_actual_task_song_list(self):
        client = Mock()
        client._medal_call.return_value = (0, {"songList": [{"songInfo": {}}]})
        with self.assertRaises(audio.AudioHTTPError):
            audio.free_tracks(client, SINGER)

    def test_invalid_queries_do_not_request(self):
        client = Mock()
        for mid, count in (("invalid/target", 6), (SINGER, 0), (SINGER, 21), (SINGER, True)):
            with self.subTest(mid=mid, count=count), self.assertRaises(audio.AudioHTTPError):
                audio.free_tracks(client, mid, count=count)
        client._medal_call.assert_not_called()


class MediaHTTPTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(uin="offline-account", cookie="private-cookie")
        self.client._medal_call.return_value = (0, {"sip": ["http://aqqmusic.tc.qq.com/"],
            "midurlinfo": [{"songmid": MID, "purl": "C400track.m4a?vkey=private-vkey", "result": 0}]})

    def test_cdn_receives_no_account_credentials(self):
        response = Mock(status=200, headers={"Content-Type": "audio/mp4", "Content-Length": "13"})
        response.read1.side_effect = [b"offline-audio", b""]
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = response
        with patch.object(audio.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(audio.fetch_free_audio(self.client, TRACK), b"offline-audio")
        req = opener.open.call_args.args[0]
        self.assertTrue(req.full_url.startswith("https://aqqmusic.tc.qq.com/"))
        self.assertIsNone(req.get_header("Cookie"))
        self.assertIsNone(req.get_header("Authorization"))
        self.assertIsNone(req.get_header("X-auth-ticket"))

    def test_external_trial_absolute_and_malformed_media_addresses_are_rejected(self):
        for base, relative in (("https://evil.example/", "C400.m4a"),
                               ("https://a.qq.com/", "https://b.qq.com/C400.m4a"),
                               ("https://a.qq.com/", "//b.qq.com/C400.m4a"),
                               ("https://a.qq.com/", "RS02try.m4a"),
                               ("https://a.qq.com:444/", "C400.m4a"),
                               ("https://a.qq.com/", "C400.m4a" + chr(10)),
                               ("https://user:secret@a.qq.com/", "C400.m4a")):
            with self.subTest(base=base, relative=relative), self.assertRaises(audio.AudioHTTPError):
                audio._media_url(base, relative)

    def test_bad_media_status_mime_and_network_errors_never_echo_secrets(self):
        for status, mime, error in ((206, "audio/mp4", None), (200, "text/html", None),
                                    (200, "audio/mp4", RuntimeError("private-vkey private-cookie"))):
            response = Mock(status=status, headers={"Content-Type": mime})
            response.read1.side_effect = [b"audio", b""]
            opener = MagicMock()
            opener.open.return_value.__enter__.return_value = response
            if error:
                opener.open.side_effect = error
            with self.subTest(status=status, mime=mime, error=bool(error)), \
                 patch.object(audio.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(audio.AudioHTTPError) as raised:
                    audio.fetch_free_audio(self.client, TRACK)
            self.assertNotIn("private", str(raised.exception))

    def test_unmatched_vkey_track_stops_before_cdn(self):
        data = self.client._medal_call.return_value[1]
        data["midurlinfo"][0]["songmid"] = "different-track"
        with patch.object(audio.urllib.request, "build_opener") as build:
            with self.assertRaises(audio.AudioHTTPError):
                audio.fetch_free_audio(self.client, TRACK)
        build.assert_not_called()

    def test_missing_invalid_oversize_or_mismatched_full_response_length_is_rejected(self):
        for length in (None, "invalid", "0", "16000001", "12", "14"):
            response = Mock(status=200, headers={"Content-Type": "audio/mp4",
                                                 "Content-Length": length})
            response.read1.side_effect = [b"offline-audio", b""]
            opener = MagicMock()
            opener.open.return_value.__enter__.return_value = response
            with self.subTest(length=length), \
                 patch.object(audio.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(audio.AudioHTTPError):
                    audio.fetch_free_audio(self.client, TRACK)


class PCMTests(unittest.TestCase):
    def test_positions_come_from_samples_and_are_paced_against_elapsed_time(self):
        now = [0.]
        progress = []
        def sleep(seconds):
            now[0] += seconds
        result = audio._consume_pcm(io.BytesIO(b"\x00\x00" * 48_000).read, 1,
                                    clock=lambda: now[0], sleep=sleep, progress=progress.append)
        self.assertEqual(result["decoded_samples"], 48_000)
        self.assertEqual(result["processed_seconds"], 1)
        self.assertEqual(result["elapsed_seconds"], 1)
        self.assertTrue(all(x["elapsed_seconds"] >= x["processed_seconds"] for x in progress))

    def test_empty_truncated_or_half_sample_is_not_completion(self):
        for data, seconds in ((b"", 10), (b"\x00", 1), (b"\x00\x00" * 48_000, 10)):
            with self.subTest(size=len(data)), self.assertRaises(audio.AudioHTTPError):
                audio._consume_pcm(io.BytesIO(data).read, seconds, sleep=lambda _: None)

    def test_cancellation_never_processes_or_reports_completion(self):
        cancel = threading.Event()
        cancel.set()
        read = Mock()
        with self.assertRaises(audio.AudioHTTPError):
            audio._consume_pcm(read, 1, cancel=cancel)
        read.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "Optional pure-computation ffmpeg decoder unavailable")
    def test_real_decoder_resamples_audio_and_consumes_measured_samples(self):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setnchannels(2)
            wav.setsampwidth(2)
            wav.setframerate(24_000)
            wav.writeframes(b"\x00" * (3_000 * 2 * 2))
        started = time.monotonic()
        result = audio.decode_realtime(stream.getvalue(), .125)
        self.assertEqual(result["decoded_samples"], 6_000)
        self.assertGreaterEqual(result["elapsed_seconds"], .125 - .002)
        self.assertGreaterEqual(time.monotonic() - started, .125)
        self.assertTrue(result["ended"])
        self.assertFalse(result["task_verified"])

    def test_missing_decoder_stops_before_subprocess(self):
        with patch.object(audio.shutil, "which", return_value=None), \
             patch.object(audio.subprocess, "Popen") as popen:
            with self.assertRaises(audio.AudioHTTPError):
                audio.decode_realtime(b"media", 1)
        popen.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "Optional pure-computation ffmpeg decoder unavailable")
    def test_truncated_wave_inside_metadata_tolerance_does_not_count_as_ended(self):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48_000)
            wav.writeframes(b"\x00" * 24_000)  # .25 seconds declared by the header.
        with self.assertRaises(audio.AudioHTTPError):
            audio.decode_realtime(stream.getvalue()[:-4_800], .25)

    def test_blocked_decoder_can_be_cancelled_without_waiting_for_song_deadline(self):
        stopped = threading.Event()
        class Output:
            def read(self, size):
                stopped.wait(3)
                return b""
            def close(self):
                pass
        process = Mock(stdin=io.BytesIO(), stdout=Output())
        process.poll.side_effect = lambda: -9 if stopped.is_set() else None
        process.kill.side_effect = stopped.set
        process.wait.return_value = -9
        cancel = threading.Event()
        timer = threading.Timer(.05, cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            with patch.object(audio.shutil, "which", return_value="offline-ffmpeg"), \
                 patch.object(audio.subprocess, "Popen", return_value=process) as popen:
                with self.assertRaisesRegex(audio.AudioHTTPError, "取消"):
                    audio.decode_realtime(b"media-bytes-only", 600, cancel=cancel)
            self.assertLess(time.monotonic() - started, 1.5)
            args = popen.call_args.args[0]
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "pipe")
            self.assertFalse(any("http" in x or "Cookie" in x for x in args))
        finally:
            timer.cancel()

    def test_decoder_stall_is_not_repaid_by_faster_sample_consumption(self):
        now, sleeps, chunks = [0.], [], [b"\x00\x00" * 12_000] * 2
        def read(size):
            now[0] += 2.
            return chunks.pop() if chunks else b""
        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds
        result = audio._consume_pcm(read, .5, clock=lambda: now[0], sleep=sleep)
        self.assertEqual(sleeps, [.25, .25])
        self.assertEqual(result["processed_seconds"], .5)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(uin="offline-account", cookie="private-cookie")
        self.measured = {"ended": True, "decoder": "ffmpeg-pipe",
                         "decoded_samples": 48_000 * 210, "sample_rate": 48_000,
                         "processed_seconds": 210, "elapsed_seconds": 210.01}

    def test_current_serializer_uses_real_samples_and_report_assembly_timestamp(self):
        response = Mock(status=200)
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = response
        with patch.object(audio.urllib.request, "build_opener", return_value=opener), \
             patch.object(audio.time, "time", return_value=1234567890.99):
            result = audio.report_measured_audio(self.client, TRACK, self.measured, "1234567890")
        request = opener.open.call_args.args[0]
        parsed = urlsplit(request.full_url)
        self.assertEqual(parsed.netloc, "stat6.y.qq.com")
        self.assertEqual(parse_qs(parsed.query), {
            "Count": ["1"], "Fqq": ["offline-account"], "Fguid": ["1234567890"],
            "Ffromtag1": ["10050"], "Ffromtag2": [str(TRACK.song_id)],
            "Fsong_id": [str(TRACK.song_id)], "Fplay_time": ["210"],
            "Fstart_time": ["1234567890"], "Ftype": ["3"],
            "Fversion": ["1"], "Fid1": ["0"]})
        self.assertTrue(result["reported"])
        self.assertFalse(result["task_verified"])

    def test_incomplete_unpaced_mismatched_or_already_reported_media_never_reports(self):
        cases = [{"ended": False}, {"elapsed_seconds": 1}, {"decoded_samples": 2},
                 {"processed_seconds": 999}, {"_report_attempted": True},
                 {"decoder": "invented-sdk"}]
        with patch.object(audio.urllib.request, "build_opener") as opener:
            for extra in cases:
                with self.subTest(extra=extra), self.assertRaises(audio.AudioHTTPError):
                    audio.report_measured_audio(self.client, TRACK, {**self.measured, **extra}, "1234567890")
        opener.assert_not_called()

    def test_uncertain_report_is_sanitized_and_cannot_be_retried(self):
        opener = Mock()
        opener.open.side_effect = RuntimeError("private-cookie private-account-url")
        with patch.object(audio.urllib.request, "build_opener", return_value=opener):
            for attempt in range(2):
                with self.assertRaises(audio.AudioHTTPError) as raised:
                    audio.report_measured_audio(self.client, TRACK, self.measured, "1234567890")
                self.assertNotIn("private", str(raised.exception))
        self.assertEqual(opener.open.call_count, 1)


if __name__ == "__main__":
    unittest.main()
