"""Offline-only, single-attempt Luna comment protocol and privacy checks."""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_actions as actions
from modules.douyin_fans.qishui import API_HOST, TASK_HOST


TRACK = "424242"
RECEIPT = "8000000000000000001"
TEXT = "这是一条经过确认的测试评论。"
SECRET = "offline-comment-session-secret"
TOKEN = "offline-comment-token-secret"


def service():
    return {"host": API_HOST, "headers": {"Cookie": "sessionid=" + SECRET,
            "x-tt-token": TOKEN, "User-Agent": "Offline Luna client"},
            "cookies": [], "common_params": {"channel": "appstore", "version_name": "21.8.0"}}


def accepted_payload(*, receipt=RECEIPT, count="1"):
    return {"status_info": {"now": 1795878435, "log_id": "not-returned"},
            "created_comment": receipt, "view_detail": {"count": count, "is_show": True},
            "comment_token": "offline-response-comment-token"}


class QishuiSubmitCommentTests(unittest.TestCase):
    def submit(self, body=None, *, status=200, credentials=None, text=TEXT, track=TRACK, headers=None):
        self.seen = []
        def handler(request):
            self.seen.append(request)
            return httpx.Response(status, json=accepted_payload() if body is None else body, headers=headers)
        return actions.submit_comment(track_id=track, text=text, service=service() if credentials is None else credentials,
                                      transport=httpx.MockTransport(handler))

    def test_exact_single_post_body_types_and_private_receipt(self):
        out = self.submit()
        self.assertEqual(len(self.seen), 1)
        request = self.seen[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url.copy_with(query=None)), actions.BASE_URL + actions.COMMENT_PATH)
        self.assertEqual(dict(request.url.params), {"channel": "appstore", "version_name": "21.8.0",
            "aid": "8478", "app_name": "luna", "device_platform": "iphone"})
        self.assertEqual(request.headers["content-type"], "application/json; encoding=utf-8")
        self.assertNotIn("content-encoding", request.headers)
        self.assertEqual(request.headers["user-agent"], "Offline Luna client")
        self.assertEqual(json.loads(request.content), {"reply_to_reply_id": "", "group_id": TRACK,
            "ab_param": '{"enable_sticker":0}', "reply_to_user_id": "", "comment_type": 0,
            "text_extra": [], "group_type": 0, "hashtags": [], "text": TEXT})
        self.assertTrue(out["accepted"])
        self.assertFalse(out["ambiguous"])
        self.assertEqual(out["receipt_id"], RECEIPT)
        self.assertIsNone(out["attempts"][0]["business_code"])
        self.assertNotIn(RECEIPT, str(out["attempts"]))
        self.assertNotIn(TEXT, str(out["attempts"]))
        self.assertNotIn("comment_token", out)
        self.assertNotIn("task_completed", out)

    def test_integrity_header_is_bound_to_actual_fresh_json_bytes(self):
        digests = []
        for text in (TEXT, '第二条\n带制表符\t和引号"及表情🙂'):
            with self.subTest(text=text):
                credentials = service()
                credentials["headers"].update({"x-common-params-v2": "aid=8478&app_name=luna",
                    "x-ss-stub": "captured-stale-digest", "x-ss-dp": "1128"})
                out = self.submit(credentials=credentials, text=text)
                self.assertTrue(out["accepted"])
                self.assertEqual(len(self.seen), 1)
                request = self.seen[0]
                expected = httpx.Request("POST", actions.BASE_URL,
                                        json=json.loads(request.content)).content
                self.assertEqual(request.content, expected)
                self.assertIn(text.split("\n")[0].encode("utf-8"), request.content)
                digest = hashlib.md5(request.content).hexdigest().upper()
                self.assertEqual(request.headers["x-ss-stub"], digest)
                self.assertEqual(request.headers["x-ss-dp"], "8478")
                self.assertEqual(request.headers["content-length"], str(len(request.content)))
                self.assertNotIn(digest, str(out))
                self.assertNotIn("captured-stale-digest", str(request.headers))
                digests.append(digest)
        self.assertNotEqual(digests[0], digests[1])

    def test_routing_aid_uses_only_one_matching_current_context_value(self):
        for context in ("aid=8478", "app_name=luna&aid=8478&version=1", "%61id=%38%34%37%38"):
            with self.subTest(context=context):
                credentials = service()
                credentials["headers"]["x-common-params-v2"] = context
                self.assertTrue(self.submit(credentials=credentials)["accepted"])
                self.assertEqual(self.seen[0].headers["x-ss-dp"], "8478")
                self.assertEqual(self.seen[0].headers["x-common-params-v2"], context)

    def test_missing_invalid_duplicate_or_conflicting_context_does_not_guess_a_route(self):
        contexts = (None, "", "app_name=luna", "aid=", "aid=abc", "aid=+8478",
                    "aid=08478", "aid=1128", "aid=8478&aid=8478",
                    "aid=8478&aid=1128", "aid=8478&broken",
                    "&".join(["version=1"] * 256 + ["aid=8478"]))
        for context in contexts:
            with self.subTest(context=context):
                credentials = service()
                credentials["headers"]["x-ss-dp"] = "stale-route"
                if context is not None:
                    credentials["headers"]["x-common-params-v2"] = context
                self.assertTrue(self.submit(credentials=credentials)["accepted"])
                self.assertEqual(len(self.seen), 1)
                self.assertNotIn("x-ss-dp", self.seen[0].headers)
                self.assertEqual(self.seen[0].url.params["aid"], "8478")

    def test_comment_cookie_jar_keeps_exact_and_parent_domains(self):
        client = httpx.Client
        for domain in (API_HOST, "." + API_HOST, "qishui.com", ".qishui.com"):
            credentials = service()
            credentials["headers"].pop("Cookie")
            credentials["cookies"] = [{"name": "sessionid", "value": SECRET, "domain": domain},
                {"name": "sid_tt", "value": "foreign-cookie-secret", "domain": ".amemv.com"}]
            jars = []
            def offline_client(*args, **kwargs):
                jars.append([(cookie.name, cookie.domain) for cookie in kwargs["cookies"].jar])
                return client(*args, **kwargs)
            with self.subTest(domain=domain), patch("httpx.Client", side_effect=offline_client):
                self.assertTrue(self.submit(credentials=credentials)["accepted"])
                self.assertEqual(jars, [[("sessionid", domain)]])
                self.assertEqual(len(self.seen), 1)
                self.assertEqual(self.seen[0].headers["cookie"], "sessionid=" + SECRET)
                self.assertEqual(self.seen[0].url.host, API_HOST)

    def test_receipt_accepts_and_listed_count_only_marks_visibility(self):
        # A new comment is often not listed yet (count 0 / missing), but the
        # server-issued receipt still proves the create was accepted.
        for count in (1, "1", 2, "2"):
            with self.subTest(count=count):
                out = self.submit(accepted_payload(count=count))
                self.assertTrue(out["accepted"])
                self.assertTrue(out["visible"])
        for count in (0, "0", True, False, 1.0, "01", "1.0", None, [], {}):
            with self.subTest(count=count):
                out = self.submit(accepted_payload(count=count))
                self.assertTrue(out["accepted"])
                self.assertFalse(out["visible"])
                self.assertEqual(out["receipt_id"], RECEIPT)
                self.assertEqual(len(self.seen), 1)

    def test_receipt_requires_a_positive_integer_string(self):
        for receipt in (int(RECEIPT), 1, True, "0", "00", "01", "-1", "+1", " 1", "１",
                        "9" * 33, None, [], {"id": RECEIPT}):
            with self.subTest(receipt=receipt):
                out = self.submit(accepted_payload(receipt=receipt))
                self.assertFalse(out["accepted"])
                self.assertTrue(out["ambiguous"])
                self.assertEqual(out["receipt_id"], "")
        self.assertTrue(self.submit(accepted_payload(receipt="1"))["accepted"])

    def test_missing_details_and_unproven_business_code_types_are_ambiguous(self):
        bodies = [{}, {"view_detail": {"count": "1"}},
                  {"created_comment": RECEIPT},
                  {**accepted_payload(), "view_detail": []}]
        for body in bodies:
            with self.subTest(body=body):
                out = self.submit(body)
                self.assertEqual(out["accepted"], body.get("created_comment") == RECEIPT)
                self.assertEqual(out["ambiguous"], not out["accepted"])
                self.assertEqual(len(self.seen), 1)
                self.seen.clear()
        for code in (False, True, "0", None, []):
            with self.subTest(status_code=code):
                out = self.submit({**accepted_payload(), "status_code": code})
                self.assertFalse(out["accepted"])
                self.assertTrue(out["ambiguous"])
                self.assertEqual(len(self.seen), 1)
                self.seen.clear()
        out = self.submit({**accepted_payload(), "status_code": 0})
        self.assertTrue(out["accepted"])
        self.assertEqual(out["attempts"][0]["business_code"], 0)

    def test_explicit_business_errors_reject_without_adopting_a_receipt(self):
        for code, status in ((8, 200), (1, 200), (-1, 200), (8, 401), (1, 500)):
            with self.subTest(code=code, status=status):
                out = self.submit({**accepted_payload(), "status_code": code, "status_msg": SECRET}, status=status)
                self.assertFalse(out["accepted"])
                self.assertFalse(out["ambiguous"])
                self.assertEqual(out["receipt_id"], "")
                self.assertEqual(out["attempts"][0]["business_code"], code)
                self.assertNotIn(SECRET, str(out))
                self.assertEqual(len(self.seen), 1)

    def test_http_errors_and_redirects_are_not_retried_or_followed(self):
        for status in (302, 303, 307, 400, 429, 500, 503):
            with self.subTest(status=status):
                out = self.submit(status=status, headers={"Location": "https://evil.example/?token=" + SECRET})
                self.assertFalse(out["accepted"])
                self.assertTrue(out["ambiguous"])
                self.assertEqual(out["receipt_id"], "")
                self.assertEqual(len(self.seen), 1)
                self.assertNotIn("evil.example", str(out))
                self.assertNotIn(SECRET, str(out))
                self.assertNotIn("?", out["attempts"][0]["endpoint"])

    def test_timeout_connection_errors_and_private_exception_messages_never_retry(self):
        for error in (httpx.ReadTimeout, httpx.ConnectError, ValueError):
            seen = []
            def handler(request):
                seen.append(request)
                raise error(SECRET + TOKEN + TEXT + str(request.url))
            out = actions.submit_comment(track_id=TRACK, text=TEXT, service=service(),
                                         transport=httpx.MockTransport(handler))
            self.assertEqual(len(seen), 1)
            self.assertTrue(out["ambiguous"])
            self.assertFalse(out["accepted"])
            self.assertEqual(out["receipt_id"], "")
            self.assertIn(error.__name__, out["attempts"][0]["message"])
            for private in (SECRET, TOKEN, TEXT):
                self.assertNotIn(private, str(out))

    def test_empty_html_oversized_deep_or_wrong_root_response_is_ambiguous(self):
        bodies = [b"", b"<html>" + SECRET.encode(), b"[]", b"null",
                  b"[" * 3000 + b"0" + b"]" * 3000,
                  b"x" * (actions.MAX_RESPONSE_BYTES + 1)]
        for body in bodies:
            seen = []
            def handler(request):
                seen.append(request)
                return httpx.Response(200, content=body)
            out = actions.submit_comment(track_id=TRACK, text=TEXT, service=service(),
                                         transport=httpx.MockTransport(handler))
            self.assertEqual(len(seen), 1)
            self.assertTrue(out["ambiguous"])
            self.assertFalse(out["accepted"])
            self.assertNotIn(SECRET, str(out))

    def test_validation_is_offline_and_does_not_modify_approved_text(self):
        self.assertEqual(actions.validate_comment(int(TRACK), TEXT), TRACK)
        invalid = [(value, TEXT) for value in (None, True, "../evil", "0", "1?token=secret", "１２")]
        invalid += [(TRACK, value) for value in (None, b"text", "", " \n", "x\x00y", "x\x7fy",
                                                 "x" * (actions.MAX_COMMENT_CHARS + 1), "\ud800")]
        seen = []
        for track, text in invalid:
            with self.subTest(track=track, text=repr(text)[:30]):
                with self.assertRaises(ValueError):
                    actions.validate_comment(track, text)
                out = actions.submit_comment(track_id=track, text=text, service=service(),
                                             transport=httpx.MockTransport(lambda request: seen.append(request)))
                self.assertFalse(out["accepted"])
                self.assertFalse(out["ambiguous"])
                self.assertEqual(out["attempts"], [])
        self.assertEqual(seen, [])
        exact = "  " + TEXT + "\n第二行\t  "
        self.assertTrue(self.submit(text=exact, track=int(TRACK))["accepted"])
        self.assertEqual(json.loads(self.seen[0].content)["text"], exact)

    def test_host_isolation_and_direct_header_arguments_are_revalidated(self):
        seen = []
        for value in (None, {}, {**service(), "host": TASK_HOST},
                      {key: item for key, item in service().items() if key != "host"}):
            out = actions.submit_comment(track_id=TRACK, text=TEXT, service=value,
                                         transport=httpx.MockTransport(lambda request: seen.append(request)))
            self.assertEqual(out["attempts"], [])
        self.assertEqual(seen, [])
        credentials = service()
        credentials["headers"].update({"Host": "evil.example", "X-Gorgon": "signature-secret",
            "X-Argus": "signature-secret", "Authorization": "foreign-secret",
            "Content-Encoding": "gzip", "Content-Type": "malicious/type",
            "Accept": "bad\r\nInjected: secret"})
        credentials["cookies"] = [{"name": "sid_tt", "value": "foreign-cookie-secret", "domain": TASK_HOST}]
        credentials["common_params"].update({"aid": 1, "app_name": "aweme", "device_platform": "android",
            "sessionid": "query-secret", "group_id": "999", "url": "https://evil.example"})
        self.assertTrue(self.submit(credentials=credentials)["accepted"])
        request = self.seen[0]
        self.assertEqual(request.headers["host"], API_HOST)
        for key in ("x-gorgon", "x-argus", "authorization", "content-encoding"):
            self.assertNotIn(key, request.headers)
        self.assertEqual(request.headers["content-type"], "application/json; encoding=utf-8")
        self.assertNotIn("foreign-cookie-secret", str(request.headers))
        self.assertNotIn("query-secret", str(request.url))
        self.assertEqual(request.url.params["aid"], "8478")
        self.assertEqual(json.loads(request.content)["group_id"], TRACK)

    def test_credentials_are_not_submitted_as_text_or_returned_as_receipts(self):
        seen = []
        out = actions.submit_comment(track_id=TRACK, text=TEXT + SECRET, service=service(),
                                     transport=httpx.MockTransport(lambda request: seen.append(request)))
        self.assertEqual(seen, [])
        self.assertEqual(out["attempts"], [])
        credentials = service()
        credentials["headers"]["x-tt-token-supplement"] = RECEIPT
        out = self.submit(credentials=credentials)
        self.assertFalse(out["accepted"])
        self.assertTrue(out["ambiguous"])
        self.assertNotIn(RECEIPT, str(out))
        self.assertNotIn("offline-response-comment-token", str(out))


class QishuiReadbackCommentTests(unittest.TestCase):
    def read(self, body, *, status=200, headers=None):
        self.seen = []
        def handler(request):
            self.seen.append(request)
            return httpx.Response(status, json=body, headers=headers)
        return actions.readback_comment(track_id=TRACK, receipt_id=RECEIPT, service=service(),
                                         transport=httpx.MockTransport(handler))

    def test_exact_single_first_page_get_and_found_receipt(self):
        out = self.read({"status_info": {"now": 1795878435}, "has_more": True,
                         "comments": [{"id": RECEIPT, "content": SECRET, "user": {"id": TOKEN}}],
                         "cursor": "private-cursor"})
        self.assertEqual(len(self.seen), 1)
        request = self.seen[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(str(request.url.copy_with(query=None)), actions.BASE_URL + actions.COMMENTS_PATH)
        self.assertEqual(dict(request.url.params), {"channel": "appstore", "version_name": "21.8.0",
            "aid": "8478", "app_name": "luna", "device_platform": "iphone",
            "ab_param": '{"enable_sticker":1}', "count": "20", "group_id": TRACK,
            "group_type": "0", "sort_type": "time", "cursor": "", "image_strategy": "2"})
        self.assertEqual(request.content, b"")
        self.assertNotIn("content-type", request.headers)
        self.assertTrue(out["read_back"])
        self.assertTrue(out["visible"])
        self.assertFalse(out["page_complete"])
        self.assertTrue(out["has_more"])
        self.assertEqual(out["availability"], "page_read")
        self.assertIsNone(out["attempts"][0]["business_code"])
        for private in (SECRET, TOKEN, RECEIPT, "private-cursor"):
            self.assertNotIn(private, str(out))

    def test_get_uses_current_routing_context_without_a_body_digest(self):
        credentials = service()
        credentials["headers"].update({"x-common-params-v2": "aid=8478&app_name=luna",
            "x-ss-stub": "stale-post-digest", "x-ss-dp": "1128"})
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"comments": [], "has_more": False})
        out = actions.readback_comment(track_id=TRACK, receipt_id=RECEIPT, service=credentials,
                                      transport=httpx.MockTransport(handler))
        self.assertEqual(out["availability"], "page_read")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].method, "GET")
        self.assertEqual(seen[0].headers["x-ss-dp"], "8478")
        self.assertNotIn("x-ss-stub", seen[0].headers)
        self.assertNotIn("content-type", seen[0].headers)
        self.assertEqual(seen[0].content, b"")

    def test_absence_is_only_not_in_page_even_when_server_reports_no_more(self):
        for has_more in (True, False, None, "false"):
            with self.subTest(has_more=has_more):
                out = self.read({"comments": [{"id": "8000000000000000002"}], "has_more": has_more})
                self.assertFalse(out["read_back"])
                self.assertFalse(out["visible"])
                self.assertEqual(out["page_complete"], has_more is False)
                self.assertEqual(out["availability"], "page_read")
                self.assertIn("不能据此判断发布失败", out["message"])
                self.assertEqual(len(self.seen), 1)
        self.assertFalse(self.read({"comments": []})["visible"])

    def test_business_errors_redirects_and_bad_pages_mean_not_read(self):
        cases = [(200, {"status_code": 8, "comments": [{"id": RECEIPT}]}),
                 (200, {"status_code": False, "comments": [{"id": RECEIPT}]}),
                 (500, {"comments": [{"id": RECEIPT}]}), (302, {"comments": [{"id": RECEIPT}]}),
                 (200, []), (200, {"comments": None}), (200, {"comments": [None]}),
                 (200, {"comments": [{"id": RECEIPT}] * 201})]
        for status, body in cases:
            with self.subTest(status=status, body=str(body)[:50]):
                out = self.read(body, status=status, headers={"Location": "https://evil.example/?token=" + SECRET})
                self.assertFalse(out["read_back"])
                self.assertIsNone(out["visible"])
                self.assertFalse(out["page_complete"])
                self.assertEqual(len(self.seen), 1)
                self.assertNotIn(SECRET, str(out))
                self.assertNotIn("evil.example", str(out))

    def test_invalid_inputs_and_host_do_not_request(self):
        seen = []
        transport = httpx.MockTransport(lambda request: seen.append(request))
        cases = [("../bad", RECEIPT, service()), ("0", RECEIPT, service()), (TRACK, "0", service()),
                 (TRACK, int(RECEIPT), service()), (TRACK, RECEIPT, {**service(), "host": TASK_HOST}),
                 (TRACK, RECEIPT, None)]
        for track, receipt, credentials in cases:
            out = actions.readback_comment(track_id=track, receipt_id=receipt, service=credentials, transport=transport)
            self.assertIsNone(out["visible"])
            self.assertEqual(out["attempts"], [])
        self.assertEqual(seen, [])

    def test_read_timeout_and_html_are_safe_and_never_post(self):
        for mode in ("timeout", "html"):
            seen = []
            def handler(request):
                seen.append(request)
                if mode == "timeout":
                    raise httpx.ReadTimeout(SECRET + RECEIPT, request=request)
                return httpx.Response(200, text="<html>" + SECRET)
            out = actions.readback_comment(track_id=TRACK, receipt_id=RECEIPT, service=service(),
                                          transport=httpx.MockTransport(handler))
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0].method, "GET")
            self.assertIsNone(out["visible"])
            self.assertNotIn(SECRET, str(out))
            self.assertNotIn(RECEIPT, str(out))


if __name__ == "__main__":
    unittest.main()
