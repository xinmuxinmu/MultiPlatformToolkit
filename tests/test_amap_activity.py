"""Offline protocol and privacy checks for the official anonymous activity reader."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs
import zipfile

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.amap import activity, capture


CONTEXT = {"act_id": "demo-act", "scene": "ugc.test:detail"}
SECRET = "synthetic-private-cookie-device-value"
ENTRY = "https://c3-activity.amap.com/app/amap-h5/2026UgcActivity/index.html"


def payload(**data):
    return {"code": 1, "data": {"actId": "demo-act", "actType": "act_detail_v2",
                                 "actName": "合成活动", "isLogin": False, **data}}


def jsonp(value, callback=activity.CALLBACK):
    return callback + "(" + json.dumps(value, ensure_ascii=False) + " );"


def step_data(*steps, logged_in=True):
    return {"isLogin": logged_in, "actData": {"common": {"roundList": [
        {"roundName": "一轮", "stepList": list(steps)}]}}}


class ActivityClientTests(unittest.TestCase):
    def client(self, handler):
        return activity.ActivityClient(transport=httpx.MockTransport(handler), clock=lambda: 1234.5)

    def read_response(self, body, *, status=200, headers=None):
        return self.client(lambda _request: httpx.Response(status, text=body, headers=headers)).read(CONTEXT)

    def test_exact_verified_anonymous_proxy_request(self):
        requests = []
        def handler(request):
            requests.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url.copy_with(query=None)), activity.PROXY_URL)
            params = parse_qs(request.url.query.decode())
            self.assertEqual(set(params), {"aoscommon", "callback", "urlname", "param", "method"})
            self.assertEqual(params["urlname"], [activity.INDEX_URL])
            self.assertEqual(params["method"], ["get"])
            self.assertEqual(params["aoscommon"], ["1"])
            self.assertEqual(params["callback"], [activity.CALLBACK])
            self.assertEqual(json.loads(params["param"][0]), [
                {"ts": 1234500, "sign": 1}, {"uid": ""}, {"act_id": "demo-act"},
                {"act_type": "act_detail_v2"}, {"models": ""}, {"scene": CONTEXT["scene"]}])
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn(SECRET, str(request.url) + str(request.headers))
            return httpx.Response(200, text=jsonp(payload()))
        result = self.client(handler).read(CONTEXT)
        self.assertEqual(len(requests), 1)
        self.assertEqual(result["name"], "合成活动")
        self.assertEqual(result["source"], "official_http_snapshot")
        self.assertEqual(result["credential_mode"], "anonymous")
        self.assertFalse(result["is_login"])
        self.assertFalse(result["task_data_available"])
        self.assertEqual(result["tasks"], [])
        self.assertTrue(result["observed_at"].endswith("+08:00"))

    def test_content_string_envelope(self):
        result = self.read_response(jsonp({"content": json.dumps(payload())}))
        self.assertEqual(result["name"], "合成活动")

    def test_wrong_identity_or_activity_type_is_rejected(self):
        for values in ({"actId": "another-act"}, {"actType": "another_type"}):
            with self.subTest(values=values), self.assertRaises(activity.AmapError):
                self.read_response(jsonp(payload(**values)))

    def test_jsonp_callback_and_trailing_script_are_rejected(self):
        for body in (jsonp(payload(), "evilCallback"), json.dumps(payload()),
                     jsonp(payload()) + "alert('executed')",
                     activity.CALLBACK + "(not-json);",
                     activity.CALLBACK + "(" + json.dumps(payload()) + "/*comment*/);"):
            with self.subTest(body=body[:40]), self.assertRaises(activity.AmapError):
                self.read_response(body)

    def test_business_failure_bool_success_and_missing_data_are_rejected(self):
        for value in ({"code": 3, "info": SECRET}, {"code": True, "data": {}},
                      {"code": 1.0, "data": {}}, {"code": 1, "data": []},
                      {"code": 1}, [], {"content": SECRET}):
            with self.subTest(value=value), self.assertRaises(activity.AmapError) as caught:
                self.read_response(jsonp(value))
            self.assertNotIn(SECRET, str(caught.exception))

    def test_string_success_code_and_bom_wrapper(self):
        data = payload()
        data["code"] = "1"
        self.assertEqual(self.read_response("\ufeff  " + jsonp(data) + " \n")["name"], "合成活动")

    def test_redirect_and_http_failure_do_not_follow(self):
        requests = []
        def handler(request):
            requests.append(request)
            return httpx.Response(302, headers={"Location": "https://example.invalid/" + SECRET})
        with self.assertRaises(activity.AmapError) as caught:
            self.client(handler).read(CONTEXT)
        self.assertEqual(len(requests), 1)
        self.assertNotIn(SECRET, str(caught.exception))
        with self.assertRaises(activity.AmapError):
            self.read_response(SECRET, status=500)

    def test_oversized_or_invalid_encoding_is_rejected(self):
        with patch.object(activity, "MAX_RESPONSE_BYTES", 32), self.assertRaises(activity.AmapError):
            self.read_response(jsonp(payload()))
        with self.assertRaises(activity.AmapError):
            self.client(lambda _r: httpx.Response(200, content=b"\xff\xfe")).read(CONTEXT)

    def test_network_errors_are_sanitized(self):
        def handler(request):
            raise httpx.ConnectError(SECRET, request=request)
        with self.assertRaises(activity.AmapError) as caught:
            self.client(handler).read(CONTEXT)
        self.assertNotIn(SECRET, str(caught.exception))

    def test_invalid_context_never_reaches_transport(self):
        calls = []
        client = self.client(lambda request: calls.append(request))
        for value in ({}, {"act_id": "x", "uid": SECRET},
                      {"act_id": "https://example.invalid"}, {"act_id": True},
                      {"act_id": "demo-act", "scene": SECRET + "/path"}, None):
            with self.subTest(value=value), self.assertRaises(activity.AmapError):
                client.read(value)
        self.assertEqual(calls, [])


class ActivityNormalizationTests(unittest.TestCase):
    def test_anonymous_or_ambiguous_login_never_provides_personal_progress(self):
        for logged_in in (False, "true", 1, None):
            result = activity.normalize_activity(step_data({"stepName": "任务", "status": 1,
                "finishedNum": 3, "totalNeedNum": 3}, logged_in=logged_in))
            self.assertFalse(result["is_login"])
            self.assertFalse(result["task_data_available"])
            self.assertEqual(result["tasks"], [])

    def test_verified_activity_tasks_stay_distinct_and_cannot_execute(self):
        result = activity.normalize_activity(step_data(
            {"stepName": "合成任务", "status": "1", "finishedNum": "2", "totalNeedNum": 2,
             "uid": SECRET, "token": SECRET},
            {"status": 2, "finishedNum": True, "totalNeedNum": 3},
            {"status": None}, {"status": 987}))
        self.assertTrue(result["task_data_available"])
        self.assertEqual(result["tasks"][0]["progress"], {"current": 2, "total": 2})
        self.assertEqual(result["tasks"][0]["status"], "官方显示已完成")
        self.assertEqual(result["tasks"][1]["progress"], None)
        for task in result["tasks"]:
            self.assertEqual(task["source"], "official_ugc_activity")
            self.assertFalse(task["can_execute"])
        for task in result["tasks"][2:]:
            self.assertEqual(task["status"], "状态未知")
        self.assertNotIn(SECRET, json.dumps(result))

    def test_material_task_name_is_kept_and_progress_status_is_derived(self):
        data = step_data({"stepName": "子任务1", "status": 3, "finishedNum": 0, "totalNeedNum": 8})
        data["actMaterial"] = {"ugc_comment_task": {"act_name": "写真实评价 领10元打车券"}}
        result = activity.normalize_activity(data)
        self.assertEqual(result["task_name"], "写真实评价 领10元打车券")
        self.assertEqual(result["tasks"][0]["progress"], {"current": 0, "total": 8})
        self.assertEqual(result["tasks"][0]["status"], "进行中")
        self.assertIn("官方写评活动", result["tasks"][0]["reason"])
        self.assertNotIn("不计入", result["tasks"][0]["reason"])

    def test_unexpected_date_objects_and_private_fields_are_not_stringified(self):
        data = {"actName": "名\n称", "actStartTime": {"uid": SECRET}, "actEndTime": [SECRET],
                "uid": SECRET, "sessionid": SECRET, "actMaterial": {"token": SECRET}}
        result = activity.normalize_activity(data)
        self.assertEqual(result["name"], "名称")
        self.assertEqual(result["start_time"], "")
        self.assertEqual(result["end_time"], "")
        self.assertNotIn(SECRET, json.dumps(result))

    def test_task_collection_is_bounded_and_missing_shape_is_unknown(self):
        steps = [{"stepName": "Task", "status": 1}] * 300
        data = {"isLogin": True, "actData": {"common": {"roundList": [
            {"stepList": steps} for _ in range(300)]}}}
        self.assertLessEqual(len(activity.normalize_activity(data)["tasks"]), 200)
        for data in ({"isLogin": True}, {"isLogin": True, "actData": {"common": []}}):
            self.assertFalse(activity.normalize_activity(data)["task_data_available"])


class CaptureContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "capture.zip"

    def archive(self, *urls, raw=None):
        with zipfile.ZipFile(self.path, "w") as archive:
            for index, url in enumerate(urls):
                archive.writestr(str(index) + "_request_response.txt",
                    "Request\r\nGET " + url + " HTTP/1.1\r\nCookie: " + SECRET + "\r\n\r\n")
            if raw is not None:
                archive.writestr("raw_request_response.txt", raw)
            archive.writestr("__MACOSX/._ignored_request_response.txt",
                "GET " + ENTRY + "?actId=another")
            archive.writestr("instructions.txt", "Forward cookies " + SECRET)
        return self.path

    def test_only_public_activity_selection_is_imported(self):
        result = capture.context_from_capture(self.archive(ENTRY +
            "?actId=demo-act&scene=ugc.test%3Adetail&uid=" + SECRET + "&sessionid=" + SECRET))
        self.assertEqual(result, CONTEXT)
        self.assertNotIn(SECRET, json.dumps(result))

    def test_foreign_host_credentials_port_and_duplicate_keys_are_not_imported(self):
        urls = ["https://c3-activity.amap.com.example.invalid/app/amap-h5/2026UgcActivity/index.html?actId=demo-act",
                ENTRY.replace("https://", "https://user:pass@") + "?actId=demo-act",
                ENTRY.replace(".com/", ".com:8443/") + "?actId=demo-act",
                ENTRY + "?actId=demo-act&actId=another",
                ENTRY + "?actId=demo-act&scene=one&scene=two"]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(capture.context_from_capture(self.archive(url)), {})

    def test_multiple_distinct_targets_are_rejected(self):
        with self.assertRaises(activity.AmapError):
            capture.context_from_capture(self.archive(ENTRY + "?actId=one", ENTRY + "?actId=two"))

    def test_embedded_get_in_body_is_not_an_activity_entry(self):
        raw = ("Request\r\nPOST https://m5.amap.com/log HTTP/1.1\r\n\r\n"
               "GET " + ENTRY + "?actId=demo-act HTTP/1.1\r\n")
        self.assertEqual(capture.context_from_capture(self.archive(raw=raw)), {})

    def test_unreadable_archive_uses_fixed_public_error(self):
        self.path.write_bytes(SECRET.encode())
        with self.assertRaises(activity.AmapError) as caught:
            capture.context_from_capture(self.path)
        self.assertNotIn(SECRET, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
