"""Offline checks for the narrowly gated public catalogue fallback."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui


ARTIST = "123456789"
ANCHOR = "234567890"
SEED = "345678901"
SECRET = "offline-fallback-session-secret"
SERVICE = {"host": qishui.API_HOST, "headers": {"cookie": "sessionid=" + SECRET},
           "cookies": [], "common_params": {}}
TRACK = {"id": SEED, "name": "实时公开曲目", "duration_ms": 180000,
         "artist_ids": [ARTIST]}


def native_content():
    return {"artist": {"id": ARTIST, "anchor_uid": ANCHOR, "name": "原生歌手资料"},
            "artist_available": True, "tracks": [], "tracks_available": False,
            "catalogue_complete": False, "attempts": [{
                "method": "POST",
                "endpoint": f"https://{qishui.API_HOST}/luna/artists/{ARTIST}/tracks",
                "http_status": 200, "business_code": None, "body_kind": "empty",
                "response_bytes": 0, "message": "内容接口未返回正文。"}]}


def public_content():
    return {"artist": {"id": ARTIST, "name": "公开资料不能替换原生主播"},
            "tracks": [deepcopy(TRACK)], "tracks_available": True,
            "source": "official_public_share", "tracks_source": "official_public_share",
            "catalogue_complete": False, "attempts": [{
                "method": "GET", "endpoint": "https://music.example.invalid/public-share",
                "http_status": 200, "body_kind": "html", "response_bytes": 123,
                "message": "已读取实时公开曲目。"}]}


class CatalogueFallbackTests(unittest.TestCase):
    def invoke(self, native=None, public=None, *, capture=None, **kwargs):
        native = native_content() if native is None else native
        public = public_content() if public is None else public
        with (patch.object(qishui, "fetch_content", return_value=deepcopy(native)) as primary,
              patch("modules.douyin_fans.qishui_public_content.fetch_content",
                    return_value=deepcopy(public)) as fallback,
              patch("modules.douyin_fans.qishui_capture.analyze_capture",
                    return_value=capture) as analyze):
            result = qishui.fetch_content_with_fallback(ARTIST, SERVICE, **kwargs)
        return result, primary, fallback, analyze

    def test_native_success_never_requests_anonymous_content_or_capture(self):
        native = native_content()
        native.update(tracks=[deepcopy(TRACK)], tracks_available=True)
        result, primary, fallback, analyze = self.invoke(native, track_id=SEED, capture_path="unused.zip")
        self.assertEqual(result, native)
        primary.assert_called_once_with(ARTIST, SERVICE)
        fallback.assert_not_called()
        analyze.assert_not_called()

    def test_valid_empty_native_catalogue_never_falls_back(self):
        native = native_content()
        native.update(tracks_available=True)
        native["attempts"][0].update(body_kind="json", response_bytes=13, business_code=0)
        result, _, fallback, analyze = self.invoke(native, track_id=SEED, capture_path="unused.zip")
        self.assertEqual(result, native)
        fallback.assert_not_called()
        analyze.assert_not_called()

    def test_only_exact_artist_tracks_empty_success_opens_fallback(self):
        mutations = ({"method": "GET"}, {"http_status": 401},
                     {"http_status": 500}, {"body_kind": "json", "business_code": 8},
                     {"body_kind": "invalid_json"}, {"body_kind": "network_error"},
                     {"endpoint": f"https://{qishui.API_HOST}/luna/artists/999/tracks"},
                     {"endpoint": f"https://evil.invalid/luna/artists/{ARTIST}/tracks"},
                     {"endpoint": f"https://{qishui.API_HOST}/luna/artists/{ARTIST}/info"})
        for mutation in mutations:
            with self.subTest(change=mutation):
                native = native_content()
                native["attempts"][0].update(mutation)
                result, _, fallback, analyze = self.invoke(native, track_id=SEED, capture_path="unused.zip")
                self.assertEqual(result, native)
                fallback.assert_not_called()
                analyze.assert_not_called()

    def test_artist_must_be_live_available_and_match_requested_target(self):
        for changes in ({"artist_available": False}, {"artist": {}},
                        {"artist": {"id": "999", "anchor_uid": ANCHOR}}):
            with self.subTest(change=changes):
                native = native_content()
                native.update(changes)
                result, _, fallback, analyze = self.invoke(native, track_id=SEED, capture_path="unused.zip")
                self.assertEqual(result, native)
                fallback.assert_not_called()
                analyze.assert_not_called()

    def test_requested_anchor_mismatch_blocks_public_lookup(self):
        native = native_content()
        result, _, fallback, analyze = self.invoke(
            native, track_id=SEED, capture_path="unused.zip", anchor_uid="999999")
        self.assertEqual(result, native)
        fallback.assert_not_called()
        analyze.assert_not_called()
        result, _, fallback, _ = self.invoke(track_id=SEED, anchor_uid=ANCHOR)
        fallback.assert_called_once()
        self.assertTrue(result["tracks_available"])

    def test_explicit_valid_seed_preserves_live_artist_and_combines_diagnostics(self):
        native, public = native_content(), public_content()
        result, primary, fallback, analyze = self.invoke(
            native, public, track_id=SEED, capture_path="not-read.zip")
        primary.assert_called_once_with(ARTIST, SERVICE)
        analyze.assert_not_called()
        fallback.assert_called_once_with(
            ARTIST, SEED, secrets=qishui._service_secrets(qishui._clean_service(SERVICE, qishui.API_HOST)))
        self.assertEqual(result["artist"], native["artist"])
        self.assertTrue(result["artist_available"])
        self.assertEqual(result["tracks"], public["tracks"])
        self.assertTrue(result["tracks_available"])
        self.assertEqual(result["attempts"], native["attempts"] + public["attempts"])
        self.assertEqual(result["source"], "official_public_share")
        self.assertEqual(result["tracks_source"], "official_public_share")
        self.assertFalse(result["catalogue_complete"])

    def test_zip_is_only_a_seed_and_never_supplies_live_track_metadata(self):
        capture = {"ok": True, "historical": True, "target": {"artist_id": ARTIST},
                   "tracks": [{"id": "../invalid", "name": "不可用"},
                              {"id": SEED, "name": "历史旧歌名", "duration_ms": 999999}]}
        result, _, fallback, analyze = self.invoke(capture=capture, capture_path="offline.zip")
        analyze.assert_called_once_with("offline.zip", artist_id=ARTIST)
        self.assertEqual(fallback.call_args.args, (ARTIST, SEED))
        self.assertEqual(result["tracks"], [TRACK])
        self.assertNotIn("历史旧歌名", str(result))
        self.assertNotIn("999999", str(result))

    def test_multiple_capture_seeds_fill_partial_public_catalogue(self):
        capture = {"ok": True, "target": {"artist_id": ARTIST},
                   "tracks": [{"id": SEED}, {"id": "345678902"}, {"id": "345678903"}]}
        calls = []

        def public_for_seed(artist, seed, *, secrets):
            calls.append((artist, seed))
            content = public_content()
            content["tracks"] = [{**TRACK, "id": seed, "name": "实时曲目-" + seed}]
            content["attempts"][0]["response_bytes"] = int(seed[-1])
            return content

        with patch.object(qishui, "fetch_content", return_value=native_content()), \
                patch("modules.douyin_fans.qishui_public_content.fetch_content",
                      side_effect=public_for_seed), \
                patch("modules.douyin_fans.qishui_capture.analyze_capture",
                      return_value=capture):
            result = qishui.fetch_content_with_fallback(ARTIST, SERVICE, capture_path="offline.zip")
        self.assertEqual(calls, [(ARTIST, SEED), (ARTIST, "345678902"), (ARTIST, "345678903")])
        self.assertEqual([track["id"] for track in result["tracks"]],
                         [SEED, "345678902", "345678903"])
        self.assertTrue(result["tracks_available"])
        self.assertEqual(len(result["attempts"]), 1 + 3)

    def test_failed_public_seed_continues_to_next_capture_seed(self):
        capture = {"ok": True, "target": {"artist_id": ARTIST},
                   "tracks": [{"id": SEED}, {"id": "345678902"}]}
        calls = []

        def public_for_seed(artist, seed, *, secrets):
            calls.append(seed)
            content = public_content()
            if seed == SEED:
                content.update(tracks=[], tracks_available=False)
                content["attempts"][0].update(http_status=200, body_kind="invalid_html")
            else:
                content["tracks"] = [{**TRACK, "id": seed, "name": "第二首实时曲目"}]
            return content

        with patch.object(qishui, "fetch_content", return_value=native_content()), \
                patch("modules.douyin_fans.qishui_public_content.fetch_content",
                      side_effect=public_for_seed), \
                patch("modules.douyin_fans.qishui_capture.analyze_capture",
                      return_value=capture):
            result = qishui.fetch_content_with_fallback(ARTIST, SERVICE, capture_path="offline.zip")
        self.assertEqual(calls, [SEED, "345678902"])
        self.assertEqual([track["id"] for track in result["tracks"]], ["345678902"])
        self.assertTrue(result["tracks_available"])
        self.assertEqual([attempt["body_kind"] for attempt in result["attempts"][1:]],
                         ["invalid_html", "html"])

    def test_missing_or_invalid_seed_never_requests_public_content(self):
        for value in (None, "", "../invalid", "https://evil.invalid", True):
            with self.subTest(track_id=value):
                native = native_content()
                result, _, fallback, analyze = self.invoke(native, track_id=value)
                self.assertEqual(result, native)
                fallback.assert_not_called()
                analyze.assert_not_called()

    def test_capture_target_mismatch_or_no_valid_track_prevents_fallback(self):
        reports = (None, {"ok": False}, {},
                   {"ok": True, "target": {"artist_id": "999"}, "tracks": [{"id": SEED}]},
                   {"ok": True, "target": {"artist_id": ARTIST}, "tracks": []},
                   {"ok": True, "target": {"artist_id": ARTIST}, "tracks": [{"id": "bad"}]})
        for report in reports:
            with self.subTest(report=report):
                native = native_content()
                result, _, fallback, analyze = self.invoke(native, capture=report, capture_path="offline.zip")
                self.assertEqual(result, native)
                analyze.assert_called_once_with("offline.zip", artist_id=ARTIST)
                fallback.assert_not_called()

    def test_mock_transport_is_forwarded_only_when_explicit(self):
        transport = httpx.MockTransport(lambda request: (_ for _ in ()).throw(AssertionError("network")))
        _, primary, fallback, _ = self.invoke(track_id=SEED, transport=transport)
        primary.assert_called_once_with(ARTIST, SERVICE, transport=transport)
        self.assertIs(fallback.call_args.kwargs["transport"], transport)
        self.assertEqual(fallback.call_args.args, (ARTIST, SEED))
        self.assertNotIn("service", fallback.call_args.kwargs)
        self.assertNotIn("headers", fallback.call_args.kwargs)
        self.assertNotIn("cookies", fallback.call_args.kwargs)

    def test_public_failure_keeps_original_empty_body_diagnostics(self):
        native = native_content()
        public = {"tracks_available": False, "tracks": [], "attempts": [{
            "method": "GET", "endpoint": "https://music.example.invalid/public-share",
            "http_status": 503, "body_kind": "http_error", "message": "公开读取未通过。"}]}
        result, _, fallback, _ = self.invoke(native, public, track_id=SEED)
        fallback.assert_called_once()
        self.assertEqual(result["artist"], native["artist"])
        self.assertFalse(result["tracks_available"])
        self.assertEqual(result["tracks"], [])
        self.assertEqual(result["attempts"], native["attempts"] + public["attempts"])
        self.assertEqual(result["attempts"][0]["body_kind"], "empty")
        self.assertEqual(result["attempts"][0]["response_bytes"], 0)

    def test_redaction_context_reaches_anonymous_adapter_without_credentials(self):
        def safe_public(artist, seed, *, secrets):
            self.assertEqual((artist, seed), (ARTIST, SEED))
            self.assertIn(SECRET, secrets)
            content = public_content()
            content["tracks"][0]["name"] = qishui._safe_text(SECRET + " 测试", secrets)
            return content
        with (patch.object(qishui, "fetch_content", return_value=native_content()),
              patch("modules.douyin_fans.qishui_public_content.fetch_content", side_effect=safe_public)):
            result = qishui.fetch_content_with_fallback(ARTIST, SERVICE, track_id=SEED)
        self.assertNotIn(SECRET, str(result))
        self.assertIn("已隐藏", result["tracks"][0]["name"])
        self.assertNotIn("cookie", result)
        self.assertNotIn("services", result)


if __name__ == "__main__":
    unittest.main()
