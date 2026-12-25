"""Safe offline diagnostics for catalogue transport and body failures."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui


ARTIST = "123456789"
SECRET = "offline-diagnostic-session-secret"
SERVICE = {"host": qishui.API_HOST,
           "headers": {"cookie": "sessionid=" + SECRET},
           "cookies": [], "common_params": {}}
ARTIST_BODY = {"status_code": 0, "artist_info": {
    "id": ARTIST, "name": "测试歌手", "user": {"id": "234567890"}}}


class CatalogueDiagnosticTests(unittest.TestCase):
    def fetch(self, track_response, *, retries=0):
        seen = []

        def handler(request):
            seen.append(request)
            if request.method == "GET":
                return httpx.Response(200, json=ARTIST_BODY)
            return track_response

        with patch.object(qishui.time, "sleep") as wait:
            result = qishui.fetch_content(
                ARTIST, SERVICE, transport=httpx.MockTransport(handler))
        self.assertEqual(wait.call_count, retries)
        self.assertEqual([request.method for request in seen], ["GET"] + ["POST"] * (1 + retries))
        self.assertTrue(result["artist_available"])
        self.assertEqual(len(result["attempts"]), 2)
        self.assertNotIn(SECRET, str(result))
        return result, result["attempts"][1]

    def test_zero_byte_success_is_empty_and_not_network_failure(self):
        result, attempt = self.fetch(httpx.Response(
            200, content=b"", headers={"content-type": "application/json"}), retries=2)
        self.assertEqual(attempt["empty_retries"], 2)
        self.assertEqual(attempt["body_kind"], "empty")
        self.assertEqual(attempt["response_bytes"], 0)
        self.assertEqual(attempt["http_status"], 200)
        self.assertIsNone(attempt["business_code"])
        self.assertFalse(result["tracks_available"])
        self.assertEqual(result["tracks"], [])

    def test_only_empty_artist_and_catalogue_reads_repeat_and_recover(self):
        seen = []
        def handler(request):
            seen.append((request.method, request.url.path, request.content))
            if len(seen) in (1, 2, 4):
                return httpx.Response(200, content=b"")
            if request.method == "GET":
                return httpx.Response(200, json=ARTIST_BODY)
            return httpx.Response(200, json={"tracks": [{"id": "456", "artists": [{"id": ARTIST}],
                                                      "duration": 120000}]})

        with patch.object(qishui.time, "sleep") as wait:
            result = qishui.fetch_content(ARTIST, SERVICE, transport=httpx.MockTransport(handler))
        self.assertEqual([call.args[0] for call in wait.call_args_list], [1, 3, 1])
        self.assertEqual(seen[:3], [("GET", f"/luna/artists/{ARTIST}/info", b"")] * 3)
        self.assertEqual(seen[3:], [seen[3]] * 2)
        self.assertEqual(seen[3][:2], ("POST", f"/luna/artists/{ARTIST}/tracks"))
        self.assertTrue(result["artist_available"] and result["tracks_available"])
        self.assertEqual(result["tracks"][0]["duration_ms"], 120000)
        self.assertEqual([a["empty_retries"] for a in result["attempts"]], [2, 1])
        self.assertNotIn(SECRET, str(result))

    def test_valid_empty_catalogue_remains_available_json(self):
        response = httpx.Response(200, json={"status_code": 0, "tracks": []})
        result, attempt = self.fetch(response)
        self.assertEqual(attempt["body_kind"], "json")
        self.assertEqual(attempt["response_bytes"], len(response.content))
        self.assertEqual(attempt["business_code"], 0)
        self.assertTrue(result["tracks_available"])
        self.assertEqual(result["tracks"], [])

    def test_html_is_invalid_json_without_body_or_headers_echo(self):
        raw = ("<html><body>" + SECRET + "</body></html>").encode()
        result, attempt = self.fetch(httpx.Response(
            200, content=raw, headers={"content-type": "text/html",
                                       "x-private-response": SECRET}))
        self.assertEqual(attempt["body_kind"], "invalid_json")
        self.assertEqual(attempt["response_bytes"], len(raw))
        self.assertFalse(result["tracks_available"])
        self.assertNotIn("<html>", str(result))
        self.assertNotIn("x-private-response", str(result))
        for key in ("body", "raw", "headers", "response", "content"):
            self.assertNotIn(key, attempt)

    def test_nonempty_malformed_or_undecodable_body_is_invalid_json(self):
        for raw in (b"{invalid", b"\xff\xfe\x00", b" \r\n\t"):
            with self.subTest(body_length=len(raw)):
                result, attempt = self.fetch(httpx.Response(200, content=raw))
                self.assertEqual(attempt["body_kind"], "invalid_json")
                self.assertEqual(attempt["response_bytes"], len(raw))
                self.assertFalse(result["tracks_available"])

    def test_excessively_nested_json_is_not_adopted_or_echoed(self):
        raw = b"[" * 3000 + b"0" + b"]" * 3000
        result, attempt = self.fetch(httpx.Response(200, content=raw))
        # Python 3.15 的 JSON 解码器不再对 3000 层嵌套抛 RecursionError；
        # 解析成功后因顶层不是对象而不采用，也不回显正文。
        self.assertEqual(attempt["body_kind"], "json")
        self.assertEqual(attempt["message"], "内容 JSON 结构不能确认。")
        self.assertEqual(attempt["response_bytes"], len(raw))
        self.assertFalse(result["tracks_available"])
        self.assertNotIn("[[[[", str(result))

    def test_real_network_failure_reports_type_without_private_message(self):
        seen = []

        def handler(request):
            seen.append(request)
            raise httpx.ReadTimeout(SECRET + str(request.url), request=request)

        result = qishui.fetch_content(
            ARTIST, SERVICE, transport=httpx.MockTransport(handler))
        self.assertEqual(len(seen), 2)
        self.assertEqual(len(result["attempts"]), 2)
        for attempt in result["attempts"]:
            self.assertEqual(attempt["body_kind"], "network_error")
            self.assertIsNone(attempt["http_status"])
            self.assertIsNone(attempt.get("response_bytes"))
            self.assertIn("ReadTimeout", attempt["message"])
        self.assertNotIn(SECRET, str(result))
        self.assertFalse(result["artist_available"])
        self.assertFalse(result["tracks_available"])

    def test_valid_tracks_record_byte_count_without_private_metadata(self):
        response = httpx.Response(200, json={"tracks": [{
            "id": "345678901", "name": "测试曲目", "duration": 120000,
            "artists": [{"id": ARTIST}], "private_metadata": SECRET}]})
        result, attempt = self.fetch(response)
        self.assertEqual(attempt["body_kind"], "json")
        self.assertEqual(attempt["response_bytes"], len(response.content))
        self.assertTrue(result["tracks_available"])
        self.assertEqual(len(result["tracks"]), 1)
        self.assertNotIn("private_metadata", str(result))
        self.assertFalse(result["catalogue_complete"])

    def test_http_failure_and_oversize_keep_distinct_classification(self):
        cases = (
            (httpx.Response(401, content=SECRET.encode()), "http_error"),
            (httpx.Response(302, content=b"", headers={
                "location": "https://example.invalid/" + SECRET}), "redirect"),
            (httpx.Response(200, content=b"x" * (4 * 1024 * 1024 + 1)), "oversize"),
        )
        for response, kind in cases:
            with self.subTest(kind=kind):
                result, attempt = self.fetch(response)
                self.assertEqual(attempt["body_kind"], kind)
                self.assertEqual(attempt["response_bytes"], len(response.content))
                self.assertFalse(result["tracks_available"])
                self.assertNotIn("example.invalid", str(result))


if __name__ == "__main__":
    unittest.main()
