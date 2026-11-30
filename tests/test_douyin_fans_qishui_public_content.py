"""Strict, anonymous public-share metadata without playback or task writes."""
import gzip
import json
from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_public_content as public

ARTIST = "123456789"
TRACK = "234567890"
OTHER = "345678901"
SECRET = "private-public-page-test-secret"


def track(identifier=TRACK, artist=ARTIST, duration=179333, name="测试歌曲"):
    return {"id": identifier, "name": name, "duration": duration,
            "artists": [{"id": artist, "name": "测试歌手",
                         "user_info": {"id": SECRET}}],
            "play_url": "https://media.invalid/private?token=" + SECRET,
            "label_info": {"only_vip_playable": True},
            "encrypt_key": SECRET}


def payload():
    return {"loaderData": {"track_layout": {}, "track_page": {
        "track_id": TRACK, "audioWithLyricsOption": {
            "track_id": TRACK, "status_code": 0, "hasCopyright": True,
            "duration": 179.333, "trackInfo": track(),
            "previewStart": 122.112, "previewEnd": 179.332,
            "encrypt": False, "player_url": SECRET,
            "artistTracks": [{"track": track()}, {"track": track(OTHER)}],
            "albumTracks": [{"track": track("456789012")}],
            "relatedTracks": [{"track": track("567890123")}],
            "chartTracks": [{"track": track("678901234")}],
        }}}, "errors": None}


def html(data=None, *, prefix="_ROUTER_DATA = ", suffix=";"):
    data = payload() if data is None else data
    return ("<!doctype html><html><head><script>window._SSR_DATA = {\"data\":{}};"
            "</script></head><body><script>" + prefix
            + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            + suffix + "</script></body></html>")


class _Chunks(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.reads = 0
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    def close(self):
        self.closed = True


class PublicPageParserTests(unittest.TestCase):
    def parse(self, data=None, **kwargs):
        return public.parse_page(html(data, **kwargs), ARTIST, TRACK, secrets=(SECRET,))

    def unavailable(self, result):
        self.assertEqual(result["tracks"], [])
        self.assertFalse(result["tracks_available"])
        self.assertFalse(result["catalogue_complete"])
        self.assertEqual(result["source"], "official_public_share")
        self.assertNotIn(SECRET, str(result))

    def test_valid_page_has_only_normalized_main_and_artist_tracks(self):
        result = self.parse()
        self.assertTrue(result["tracks_available"])
        self.assertEqual([row["id"] for row in result["tracks"]], [TRACK, OTHER])
        self.assertEqual(result["tracks"][0], {
            "id": TRACK, "name": "测试歌曲", "duration_ms": 179333,
            "artist_ids": [ARTIST]})
        self.assertEqual(result["attempts"], [])
        self.assertFalse(result["catalogue_complete"])
        for value in (SECRET, "media.invalid", "play_url", "label_info",
                      "player_url", "user_info", "previewStart", "playable",
                      "encrypt", "456789012", "567890123", "678901234"):
            self.assertNotIn(value, str(result))

    def test_supported_direct_literal_prefixes(self):
        for prefix in ("_ROUTER_DATA = ", "window._ROUTER_DATA=",
                       "\n const _ROUTER_DATA = ", "let _ROUTER_DATA=",
                       "var _ROUTER_DATA="):
            with self.subTest(prefix=prefix):
                self.assertTrue(self.parse(prefix=prefix)["tracks_available"])

    def test_real_runtime_shape_ignores_quoted_reference_and_empty_reset(self):
        # The real script has one head literal, a quoted non-JSON assignment
        # in runtime code, and a later empty initialization in the same script.
        suffix = (r';function boot(){var hint="window._ROUTER_DATA = JSON.parse(\"{}\")";'
                  'if(!window._ROUTER_DATA){window._ROUTER_DATA = {};}return hint;}')
        self.assertTrue(self.parse(suffix=suffix)["tracks_available"])

    def test_assignments_in_strings_and_comments_are_not_bootstraps(self):
        suffix = (';/* _ROUTER_DATA = {"fake":1}; */'
                  "var text='_ROUTER_DATA = {\"fake\":2};';"
                  '// window._ROUTER_DATA = {"fake":3};\n')
        self.assertTrue(self.parse(suffix=suffix)["tracks_available"])

    def test_second_nonempty_router_literal_is_rejected(self):
        for suffix in (';window._ROUTER_DATA = {"other":1};',
                       ';if(true){_ROUTER_DATA = {"other":1};}',
                       ';_ROUTER_DATA/* comment */=/* comment */{"other":1};'):
            with self.subTest(suffix=suffix):
                self.unavailable(self.parse(suffix=suffix))

    def test_second_target_bootstrap_even_empty_is_rejected(self):
        for extra in (html(), '<script>_ROUTER_DATA = {};</script>'):
            self.unavailable(public.parse_page(html() + extra, ARTIST, TRACK))

    def test_nonhead_router_and_executable_json_wrappers_are_rejected(self):
        for prefix, suffix in (("var before=1;_ROUTER_DATA=", ";"),
                               ("_ROUTER_DATA=JSON.parse(", ");"),
                               ("_ROUTER_DATA=(", ");"),
                               ("_ROUTER_DATA=", " || {};"),
                               ("_ROUTER_DATA=", ".loaderData;")):
            with self.subTest(prefix=prefix, suffix=suffix):
                self.unavailable(self.parse(prefix=prefix, suffix=suffix))

    def test_external_and_nonjavascript_scripts_are_ignored(self):
        raw = html().replace('<script>_ROUTER_DATA', '<script src="/runtime.js">_ROUTER_DATA')
        self.unavailable(public.parse_page(raw, ARTIST, TRACK))
        raw = html().replace('<script>_ROUTER_DATA', '<script type="application/json">_ROUTER_DATA')
        self.unavailable(public.parse_page(raw, ARTIST, TRACK))

    def test_each_of_three_ids_must_match_requested_track(self):
        for where in ("page", "audio", "main"):
            data = payload()
            page = data["loaderData"]["track_page"]
            audio = page["audioWithLyricsOption"]
            (page if where == "page" else audio if where == "audio" else audio["trackInfo"])[
                "id" if where == "main" else "track_id"] = OTHER
            with self.subTest(where=where):
                self.unavailable(self.parse(data))

    def test_main_track_must_belong_to_target_artist(self):
        data = payload()
        data["loaderData"]["track_page"]["audioWithLyricsOption"]["trackInfo"]["artists"] = [{"id": OTHER}]
        self.unavailable(self.parse(data))

    def test_copyright_is_strict_boolean_true(self):
        for value in (False, 0, 1, "true", None):
            data = payload()
            data["loaderData"]["track_page"]["audioWithLyricsOption"]["hasCopyright"] = value
            with self.subTest(value=value):
                self.unavailable(self.parse(data))

    def test_status_is_strict_integer_zero(self):
        for value in (False, True, 0.0, "0", 1, None):
            data = payload()
            data["loaderData"]["track_page"]["audioWithLyricsOption"]["status_code"] = value
            with self.subTest(value=value):
                self.unavailable(self.parse(data))

    def test_main_duration_requires_valid_positive_integer_milliseconds(self):
        for value in (True, False, 0, -1, 179.333, "179333", None, 86400000):
            data = payload()
            data["loaderData"]["track_page"]["audioWithLyricsOption"]["trackInfo"]["duration"] = value
            with self.subTest(value=value):
                self.unavailable(self.parse(data))

    def test_invalid_other_rows_are_filtered_without_widening_sources(self):
        data = payload()
        audio = data["loaderData"]["track_page"]["audioWithLyricsOption"]
        audio["artistTracks"] = [None, {}, {"track": track(OTHER, duration=True)},
                                 {"track": track("456789012", artist=OTHER)},
                                 {"track": track("567890123")} ]
        result = self.parse(data)
        self.assertEqual([row["id"] for row in result["tracks"]], [TRACK, "567890123"])

    def test_missing_artist_rows_still_exposes_main_track_only(self):
        data = payload()
        del data["loaderData"]["track_page"]["audioWithLyricsOption"]["artistTracks"]
        result = self.parse(data)
        self.assertTrue(result["tracks_available"])
        self.assertEqual(len(result["tracks"]), 1)

    def test_live_hierarchy_uses_audio_artist_rows_only(self):
        data = payload()
        page = data["loaderData"]["track_page"]
        # A fresh official page places artistTracks inside audioWithLyricsOption.
        # Similar-looking page/root lists must never widen the chosen source.
        self.assertNotIn("artistTracks", page)
        page["artistTracks"] = [{"track": track("456789012")}]
        data["artistTracks"] = [{"track": track("567890123")}]
        result = self.parse(data)
        self.assertEqual([row["id"] for row in result["tracks"]], [TRACK, OTHER])
        del page["audioWithLyricsOption"]["artistTracks"]
        result = self.parse(data)
        self.assertEqual([row["id"] for row in result["tracks"]], [TRACK])

    def test_malformed_or_too_many_artist_rows_are_rejected(self):
        for rows in ({}, None, [{"track": track()}] * 201):
            data = payload()
            data["loaderData"]["track_page"]["audioWithLyricsOption"]["artistTracks"] = rows
            self.unavailable(self.parse(data))

    def test_empty_malformed_or_unclosed_html_is_unavailable(self):
        for raw in ("", "<html>empty</html>", "<script>_ROUTER_DATA = {bad};</script>",
                    "<script>_ROUTER_DATA={};", html({}), None, b"<html/>"):
            with self.subTest(length=len(raw) if raw is not None else None):
                self.unavailable(public.parse_page(raw, ARTIST, TRACK))

    def test_duplicate_json_keys_and_nonfinite_numbers_are_rejected(self):
        valid = json.dumps(payload(), ensure_ascii=False)
        mutations = (valid.replace('"errors": null', '"errors":null,"errors":null'),
                     valid.replace('"errors": null', '"errors":NaN'),
                     valid.replace('"errors": null', '"errors":Infinity'),
                     valid.replace('"errors": null', '"errors":-Infinity'),
                     valid.replace('"errors": null', '"errors":1e999'))
        for literal in mutations:
            self.unavailable(public.parse_page("<script>_ROUTER_DATA=" + literal + ";</script>", ARTIST, TRACK))

    def test_deep_or_excessively_complex_json_is_rejected(self):
        valid = json.dumps(payload())
        for extra in ("[" * 100 + "0" + "]" * 100,
                      "[" + ",".join("0" for _ in range(public.MAX_JSON_NODES + 1)) + "]"):
            literal = valid[:-1] + ',"extra":' + extra + "}"
            self.unavailable(public.parse_page("<script>_ROUTER_DATA=" + literal + ";</script>", ARTIST, TRACK))

    def test_oversize_html_and_bad_ids_are_rejected(self):
        self.unavailable(public.parse_page(html() + "x" * public.MAX_HTML_BYTES, ARTIST, TRACK))
        for identifier in (True, "-1", "https://example.invalid", "1&secret=" + SECRET):
            self.unavailable(public.parse_page(html(), identifier, TRACK))
            self.unavailable(public.parse_page(html(), ARTIST, identifier))

    def test_secret_redaction_and_url_names_are_safe(self):
        data = payload()
        audio = data["loaderData"]["track_page"]["audioWithLyricsOption"]
        audio["trackInfo"]["name"] = "测试" + SECRET
        audio["artistTracks"][1]["track"]["name"] = "https://media.invalid/private?token=" + SECRET
        result = self.parse(data)
        self.assertEqual(result["tracks"][0]["name"], "测试[已隐藏]")
        self.assertEqual(result["tracks"][1]["name"], "")
        self.assertNotIn(SECRET, str(result))
        self.assertNotIn("media.invalid", str(result))
        self.unavailable(public.parse_page(html(), ARTIST, TRACK, secrets=(TRACK,)))


class PublicPageTransportTests(unittest.TestCase):
    def fetch(self, handler):
        return public.fetch_content(ARTIST, TRACK, transport=httpx.MockTransport(handler),
                                    secrets=(SECRET,))

    def test_fixed_anonymous_get_with_no_native_claims_or_extra_query(self):
        seen = []

        def handler(request):
            seen.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url).split("?")[0], public.ENDPOINT)
            self.assertEqual(dict(request.url.params), {"track_id": TRACK})
            self.assertEqual(request.headers["user-agent"], public.USER_AGENT)
            self.assertEqual(request.content, b"")
            for name in request.headers:
                self.assertFalse(name.lower().startswith(("x-", "sdk-", "passport-")))
                self.assertNotIn(name.lower(), ("cookie", "authorization", "referer"))
            return httpx.Response(200, text=html(), headers={"set-cookie": SECRET})

        result = self.fetch(handler)
        self.assertEqual(len(seen), 1)
        self.assertTrue(result["tracks_available"])
        attempt = result["attempts"][0]
        self.assertEqual(attempt["body_kind"], "html")
        self.assertEqual(attempt["http_status"], 200)
        self.assertEqual(attempt["endpoint"], public.ENDPOINT)
        self.assertEqual(attempt["response_bytes"], len(html().encode()))
        self.assertFalse(result["catalogue_complete"])
        self.assertNotIn(TRACK, attempt["endpoint"])
        self.assertNotIn(SECRET, str(result))

    def test_redirect_is_not_followed_or_consumed(self):
        seen = []
        stream = _Chunks([SECRET.encode()])

        def handler(request):
            seen.append(request)
            return httpx.Response(302, stream=stream, headers={
                "location": "https://other.invalid/" + SECRET})

        result = self.fetch(handler)
        self.assertEqual(len(seen), 1)
        self.assertEqual(stream.reads, 0)
        self.assertTrue(stream.closed)
        self.assertEqual(result["attempts"][0]["body_kind"], "redirect")
        self.assertFalse(result["tracks_available"])
        self.assertNotIn(SECRET, str(result))

    def test_http_errors_are_not_accepted_as_metadata(self):
        for status in (400, 401, 403, 429, 500):
            result = self.fetch(lambda request: httpx.Response(status, text=html()))
            self.assertEqual(result["attempts"][0]["body_kind"], "http_error")
            self.assertEqual(result["attempts"][0]["http_status"], status)
            self.assertFalse(result["tracks_available"])

    def test_empty_malformed_and_invalid_encoding_are_distinct(self):
        for raw, kind in ((b"", "empty"), (b"not a page", "invalid_html"),
                          (b"\xff\xfe", "invalid_html"), (b" ", "invalid_html")):
            result = self.fetch(lambda request: httpx.Response(200, content=raw))
            self.assertEqual(result["attempts"][0]["body_kind"], kind)
            self.assertEqual(result["attempts"][0]["response_bytes"], len(raw))
            self.assertFalse(result["tracks_available"])

    def test_stream_stops_on_decoded_limit_and_is_closed(self):
        stream = _Chunks([b"x" * 65536] * 50)
        result = self.fetch(lambda request: httpx.Response(200, stream=stream))
        attempt = result["attempts"][0]
        self.assertEqual(attempt["body_kind"], "oversize")
        self.assertEqual(attempt["response_bytes"], public.MAX_HTML_BYTES + 65536)
        self.assertLess(stream.reads, 50)
        self.assertTrue(stream.closed)
        self.assertFalse(result["tracks_available"])

    def test_gzip_limit_counts_decoded_bytes_not_content_length(self):
        compressed = gzip.compress(b"x" * (public.MAX_HTML_BYTES + 1))
        result = self.fetch(lambda request: httpx.Response(200, content=compressed, headers={
            "content-encoding": "gzip", "content-length": str(len(compressed))}))
        attempt = result["attempts"][0]
        self.assertEqual(attempt["body_kind"], "oversize")
        self.assertGreater(attempt["response_bytes"], public.MAX_HTML_BYTES)
        self.assertFalse(result["tracks_available"])

    def test_network_failure_does_not_echo_exception_url_or_headers(self):
        def handler(request):
            raise httpx.ReadTimeout(SECRET + str(request.url), request=request)

        result = self.fetch(handler)
        attempt = result["attempts"][0]
        self.assertEqual(attempt["body_kind"], "network_error")
        self.assertIsNone(attempt["http_status"])
        self.assertIsNone(attempt["response_bytes"])
        self.assertNotIn(SECRET, str(result))
        self.assertNotIn("?", str(result))
        for name in ("headers", "body", "raw", "response", "content"):
            self.assertNotIn(name, attempt)

    def test_corrupt_compressed_response_is_unavailable(self):
        result = self.fetch(lambda request: httpx.Response(
            200, stream=_Chunks([b"not-valid-gzip-" + SECRET.encode()]),
            headers={"content-encoding": "gzip"}))
        self.assertEqual(result["attempts"][0]["body_kind"], "network_error")
        self.assertFalse(result["tracks_available"])
        self.assertNotIn(SECRET, str(result))

    def test_midstream_failure_discards_partial_html(self):
        class Broken(httpx.SyncByteStream):
            def __iter__(self):
                yield html().encode() + b" " * 65536
                raise httpx.ReadError(SECRET)

        result = self.fetch(lambda request: httpx.Response(200, stream=Broken()))
        self.assertEqual(result["attempts"][0]["body_kind"], "network_error")
        self.assertEqual(result["tracks"], [])
        self.assertFalse(result["tracks_available"])
        self.assertNotIn(SECRET, str(result))

    def test_invalid_ids_do_not_make_requests(self):
        def handler(_request):
            self.fail("Invalid public identifiers must not make a request")

        transport = httpx.MockTransport(handler)
        for artist, identifier in ((True, TRACK), (ARTIST, "x"), (ARTIST, TRACK)):
            result = public.fetch_content(artist, identifier, transport=transport,
                                           secrets=(TRACK,))
            self.assertEqual(result["attempts"], [])
            self.assertFalse(result["tracks_available"])


if __name__ == "__main__":
    unittest.main()
