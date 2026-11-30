"""Synthetic coverage for the verified native catalogue response shapes."""
import json
from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui


ARTIST = "123456789"
TRACK = {"id": "234567890", "name": "测试曲目", "duration": 180000,
         "artists": [{"id": ARTIST}], "check_context": "private-context"}
SERVICE = {"host": qishui.API_HOST, "headers": {"cookie": "sessionid=offline-only-secret",
           "x-common-params-v2": "channel=appstore&device_id=offline-device"},
           "cookies": [], "common_params": {}}


class NativeCatalogueTests(unittest.TestCase):
    def test_both_shapes_normalize_to_same_public_tracks(self):
        expected = [{"id": TRACK["id"], "name": TRACK["name"],
                     "duration_ms": 180000, "artist_ids": [ARTIST]}]
        for payload in ({"tracks": [TRACK]}, {"track_wrappers": [{"track": TRACK}]}):
            with self.subTest(shape=list(payload)):
                self.assertEqual(qishui.parse_tracks(payload, ARTIST), expected)
                self.assertNotIn("private-context", str(qishui.parse_tracks(payload, ARTIST)))

    def test_direct_shape_preserves_target_filtering_and_bounds(self):
        self.assertEqual(qishui.parse_tracks({"tracks": [TRACK]}, "999"), [])
        self.assertEqual(len(qishui.parse_tracks({"tracks": [TRACK, TRACK, None]}, ARTIST)), 1)
        for value in (None, {}, "[]", [TRACK] * 201):
            self.assertEqual(qishui.parse_tracks({"tracks": value}, ARTIST), [])
        self.assertEqual(qishui.parse_tracks({"track_wrappers": None, "tracks": [TRACK]}, ARTIST), [])

    def test_live_adapter_accepts_direct_shape_and_sends_native_context(self):
        seen = []
        def handler(request):
            seen.append(request)
            self.assertEqual(request.headers["x-common-params-v2"], SERVICE["headers"]["x-common-params-v2"])
            if request.method == "GET":
                return httpx.Response(200, json={"artist_info": {"id": ARTIST, "name": "测试歌手"}})
            self.assertEqual(json.loads(request.content), {"count": 50, "cursor": "", "sort_type": 0, "passthrough": {}})
            return httpx.Response(200, json={"status_info": {"now": 100}, "tracks": [TRACK], "next_cursor": ""})
        out = qishui.fetch_content(ARTIST, SERVICE, transport=httpx.MockTransport(handler))
        self.assertTrue(out["artist_available"])
        self.assertTrue(out["tracks_available"])
        self.assertEqual(len(out["tracks"]), 1)
        self.assertFalse(out["catalogue_complete"])
        self.assertEqual(len(seen), 2)

    def test_availability_distinguishes_empty_absent_invalid_and_oversize(self):
        for payload, available in (({"tracks": []}, True), ({}, False),
                ({"tracks": [None]}, False), ({"tracks": [TRACK] * 201}, False),
                ({"tracks": [TRACK], "status_info": []}, False)):
            def handler(request):
                return httpx.Response(200, json=payload)
            with self.subTest(keys=list(payload), available=available):
                out = qishui.fetch_content(ARTIST, SERVICE, transport=httpx.MockTransport(handler))
                self.assertEqual(out["tracks_available"], available)


if __name__ == "__main__":
    unittest.main()
