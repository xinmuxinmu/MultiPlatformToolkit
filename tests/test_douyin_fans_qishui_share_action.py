"""Offline count/shared protocol: one action report, never a message send."""
import json
from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_share_action as actions
from modules.douyin_fans.qishui import API_HOST, TASK_HOST


TRACK = "424242"
SECRET = "offline-share-action-token-secret"


def service():
    return {"host": API_HOST, "headers": {"x-tt-token": SECRET},
            "cookies": [{"name": "sessionid", "value": "offline-parent-cookie", "domain": ".qishui.com"}],
            "common_params": {"version_name": "21.8.0"}}


class ShareActionProtocolTests(unittest.TestCase):
    def submit(self, payload=None, *, status=200, track=TRACK, credentials=None, headers=None):
        self.seen = []
        def handler(request):
            self.seen.append(request)
            return httpx.Response(status, json={"status_info": {"log_id": "not-public"}} if payload is None else payload,
                                  headers=headers)
        return actions.submit_share_action(track_id=track, service=service() if credentials is None else credentials,
                                            transport=httpx.MockTransport(handler))

    def test_exact_observed_body_integer_item_and_no_message_endpoint(self):
        out = self.submit()
        self.assertTrue(out["accepted"])
        self.assertFalse(out["ambiguous"])
        self.assertEqual(len(self.seen), 1)
        request = self.seen[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.host, API_HOST)
        self.assertEqual(request.url.path, "/luna/count/shared")
        self.assertEqual(json.loads(request.content), {"items": [{"item_id": int(TRACK), "item_type": "track"}],
            "share_platform": "aweme", "extra": '{"share_source":"fans_club_music_share_task"}'})
        self.assertEqual(type(json.loads(request.content)["items"][0]["item_id"]), int)
        self.assertEqual(request.headers["x-tt-token"], SECRET)
        self.assertEqual(request.headers["cookie"], "sessionid=offline-parent-cookie")
        self.assertEqual(dict(request.url.params), {"version_name": "21.8.0", "aid": "8478",
                                                   "app_name": "luna", "device_platform": "iphone"})
        self.assertNotIn("task_complete", out)
        self.assertNotIn("not-public", str(out))
        self.assertNotIn(SECRET, str(out))
        self.assertNotIn("/im/", str(out))

    def test_positive_integer_input_is_normalized_without_allowing_boolean(self):
        self.assertTrue(self.submit(track=int(TRACK))["accepted"])
        for value in (True, False, None, "0", "01", "+1", " 1", "１", "../evil", "9" * 33):
            with self.subTest(value=value):
                out = self.submit(track=value)
                self.assertEqual(self.seen, [])
                self.assertFalse(out["accepted"])
                self.assertFalse(out["ambiguous"])

    def test_missing_or_malformed_success_and_error_fields_are_ambiguous(self):
        invalid = [{}, [], {"status_code": 0}, {"status_info": None}, {"status_info": []},
                   {"status_info": {}, "error": True}, {"status_info": {}, "error": 0}]
        invalid += [{"status_info": {}, "status_code": value} for value in (True, False, "0", None)]
        invalid += [{"status_info": {"code": value}} for value in (True, "0", None)]
        for body in invalid:
            with self.subTest(body=body):
                out = self.submit(body)
                self.assertFalse(out["accepted"])
                self.assertTrue(out["ambiguous"])
                self.assertEqual(len(self.seen), 1)
        self.assertTrue(self.submit({"status_code": 0, "status_info": {"code": 0}})["accepted"])

    def test_explicit_business_rejection_is_not_acceptance_or_an_http_retry(self):
        for body in ({"status_info": {}, "status_code": 8, "message": SECRET},
                     {"status_info": {"error_code": 7}}, {"status_info": {}, "code": -1}):
            out = self.submit(body)
            self.assertFalse(out["accepted"])
            self.assertFalse(out["ambiguous"])
            self.assertEqual(len(self.seen), 1)
            self.assertNotIn(SECRET, str(out))

    def test_redirect_and_http_errors_never_follow_or_retry(self):
        for status in (302, 307, 400, 401, 429, 500):
            out = self.submit(status=status, headers={"Location": "https://evil.example/?token=" + SECRET})
            self.assertFalse(out["accepted"])
            self.assertTrue(out["ambiguous"])
            self.assertEqual(len(self.seen), 1)
            self.assertEqual(self.seen[0].url.host, API_HOST)
            self.assertNotIn("evil.example", str(out))

    def test_timeout_and_invalid_json_are_ambiguous_and_never_repeat(self):
        for body in (None, b"", b"<html>" + SECRET.encode(), b"[" * 3000 + b"0" + b"]" * 3000,
                     b"x" * (1048576 + 1)):
            seen = []
            def handler(request):
                seen.append(request)
                if body is None:
                    raise httpx.ReadTimeout(SECRET, request=request)
                return httpx.Response(200, content=body)
            out = actions.submit_share_action(track_id=TRACK, service=service(), transport=httpx.MockTransport(handler))
            self.assertTrue(out["ambiguous"])
            self.assertFalse(out["accepted"])
            self.assertEqual(len(seen), 1)
            self.assertNotIn(SECRET, str(out))

    def test_host_and_credentials_are_revalidated_before_any_request(self):
        for credentials in ({}, {**service(), "host": TASK_HOST}, {**service(), "host": "evil.example"}):
            self.assertEqual(self.submit(credentials=credentials)["attempts"], [])
            self.assertEqual(self.seen, [])
        credentials = service()
        credentials["headers"].update({"X-Gorgon": "never-forward-signature", "Host": "evil.example"})
        credentials["cookies"].append({"name": "sid_tt", "value": "foreign-task-cookie", "domain": ".amemv.com"})
        self.assertTrue(self.submit(credentials=credentials)["accepted"])
        self.assertNotIn("x-gorgon", self.seen[0].headers)
        self.assertNotIn("foreign-task-cookie", str(self.seen[0].headers))
        self.assertEqual(self.seen[0].url.host, API_HOST)

    def test_context_secret_cannot_be_submitted_as_a_track(self):
        credentials = service()
        credentials["headers"]["x-common-params-v2"] = "device_id=" + TRACK
        self.assertEqual(self.submit(credentials=credentials)["attempts"], [])
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
