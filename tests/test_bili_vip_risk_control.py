import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.bilibili_vip import core  # noqa: E402

# 线上 412 风控页的开头（HTTP 412 或 200 时正文都是这个「出错啦!」页面）
RISK_HTML = (
    '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">\n'
    '<html lang="zh-cn">\n\n<head>\n'
    ' <meta http-equiv="Page-Enter" content="blendTrans(Duration=0.1)">\n'
    '<title>出错啦! - bilibili.com</title></head><body>'
    '<p>错误号: 412</p><p>由于触发哔哩哔哩安全风控策略，该次访问请求被拒绝。</p>'
    "</body></html>"
).encode("utf-8")

NOT_FOUND_HTML = (
    b'<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">\n'
    b'<html lang="zh-cn">\n\n<head>\n'
    b'    <meta http-equiv="Page-Enter" content="blendTrans(Duration=0.5)">\n'
    b"<title>error - bilibili.com</title></head><body>404</body></html>"
)

SIGN_URL_PART = "/x/vip/vip_center/sign_in/three_days_sign"


class FakeResponse:
    def __init__(self, status, body, content_type="application/json"):
        self.status = status
        self._body = body
        self.headers = {"Content-Type": content_type}

    def read(self):
        return self._body

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class FakeOpener:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def open(self, req, timeout=0):
        self.calls.append(req)
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def http_error(url, code, body, content_type="text/html"):
    return urllib.error.HTTPError(
        url, code, "Precondition Failed",
        {"Content-Type": content_type}, io.BytesIO(body))


class RiskControlTransportTests(unittest.TestCase):
    def make_client(self, logs=None):
        logs = logs if logs is not None else []

        def log(level, msg):
            logs.append((level, msg))

        client = core.Client("SESSDATA=test-only; bili_jct=csrf; buvid3=buvid",
                             log=log)
        return client, logs

    def test_412_is_retried_and_returns_json_once_it_clears(self):
        ok_body = json.dumps({
            "code": 0, "message": "OK",
            "data": {"three_day_sign": {"signed": True, "score": 5}},
        }).encode("utf-8")
        opener = FakeOpener([
            http_error(core.API + SIGN_URL_PART, 412, RISK_HTML),
            FakeResponse(200, ok_body),
        ])
        client, logs = self.make_client()

        with patch.object(core, "_OPENER", opener), \
                patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
            data = client.sign_status()

        self.assertEqual(data["code"], 0)
        self.assertEqual(len(opener.calls), 2)
        warnings = [msg for level, msg in logs if level == "warn"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("B站风控拦截（HTTP 412）", warnings[0])
        self.assertIn(SIGN_URL_PART, warnings[0])
        self.assertIn("重试（1/2）", warnings[0])

    def test_persistent_412_raises_clear_error_without_raw_html(self):
        url = core.API + SIGN_URL_PART
        opener = FakeOpener([http_error(url, 412, RISK_HTML) for _ in range(3)])
        client, logs = self.make_client()

        with patch.object(core, "_OPENER", opener), \
                patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
            with self.assertRaises(core.BiliRiskControl) as ctx:
                client.sign_status()

        message = str(ctx.exception)
        self.assertIn("HTTP 412", message)
        self.assertIn("错误号: 412", message)
        self.assertIn(SIGN_URL_PART, message)
        self.assertIn("重试 2 次仍未放行", message)
        self.assertNotIn("DOCTYPE", message)
        self.assertEqual(len(opener.calls), 3)
        warnings = [msg for level, msg in logs if level == "warn"]
        self.assertEqual(len(warnings), 2)
        self.assertIn("重试（2/2）", warnings[1])

    def test_200_with_risk_page_body_is_also_treated_as_risk_control(self):
        opener = FakeOpener([
            FakeResponse(200, RISK_HTML, "text/html"),
            FakeResponse(200, b'{"code": 0, "data": {}}'),
        ])
        client, _ = self.make_client()

        with patch.object(core, "_OPENER", opener), \
                patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
            data = client.sign_status()

        self.assertEqual(data["code"], 0)
        self.assertEqual(len(opener.calls), 2)

    def test_412_with_empty_body_retries_then_raises_risk_control(self):
        for as_error in (True, False):
            with self.subTest(as_error=as_error):
                responses = [
                    http_error(core.API + SIGN_URL_PART, 412, b"") if as_error else
                    FakeResponse(412, b"") for _ in range(3)
                ]
                opener = FakeOpener(responses)
                client, logs = self.make_client()
                with patch.object(core, "_OPENER", opener), \
                        patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
                    with self.assertRaises(core.BiliRiskControl):
                        client.sign_status()
                self.assertEqual(len(opener.calls), 3)
                self.assertEqual(len(logs), 2)

    def test_412_with_json_body_never_returns_even_if_code_is_zero(self):
        body = b'{"code": 0, "message": "private-server-message"}'
        for as_error in (True, False):
            with self.subTest(as_error=as_error):
                responses = [
                    http_error(core.API + SIGN_URL_PART, 412, body, "application/json") if as_error else
                    FakeResponse(412, body) for _ in range(3)
                ]
                opener = FakeOpener(responses)
                client, logs = self.make_client()
                with patch.object(core, "_OPENER", opener), \
                        patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
                    with self.assertRaises(core.BiliRiskControl) as caught:
                        client.sign_status()
                self.assertEqual(len(opener.calls), 3)
                self.assertEqual(len(logs), 2)
                self.assertNotIn("private-server-message", str(caught.exception))
                self.assertNotIn("private-server-message", repr(logs))

    def test_non_risk_empty_http_error_keeps_original_error_without_retry(self):
        opener = FakeOpener([http_error(core.API + SIGN_URL_PART, 404, b"")])
        client, logs = self.make_client()
        with patch.object(core, "_OPENER", opener), \
                patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
            with self.assertRaises(core.BiliError) as caught:
                client.sign_status()
        self.assertNotIsInstance(caught.exception, core.BiliRiskControl)
        self.assertEqual(str(caught.exception), SIGN_URL_PART + " 返回 HTTP 404")
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(logs, [])

    def test_non_risk_html_reports_http_status_and_is_not_retried(self):
        opener = FakeOpener([
            http_error(core.API + SIGN_URL_PART, 404, NOT_FOUND_HTML),
        ])
        client, logs = self.make_client()

        with patch.object(core, "_OPENER", opener), \
                patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
            with self.assertRaises(core.BiliError) as ctx:
                client.sign_status()

        self.assertNotIsInstance(ctx.exception, core.BiliRiskControl)
        message = str(ctx.exception)
        self.assertIn("HTTP 404", message)
        self.assertIn("不是 JSON", message)
        self.assertIn("text/html", message)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(logs, [])

    def test_sign_write_is_retried_after_412_and_resends_the_same_form(self):
        ok_body = json.dumps({"code": 0, "message": "OK", "data": {}}).encode()
        opener = FakeOpener([
            http_error(core.API + "/pgc/activity/score/task/sign2", 412, RISK_HTML),
            FakeResponse(200, ok_body),
        ])
        client, _ = self.make_client()

        with patch.object(core, "_OPENER", opener), \
                patch.object(core, "RISK_RETRY_DELAYS", (0.0, 0.0)):
            data = client.do_sign()

        self.assertEqual(data["code"], 0)
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual(opener.calls[0].method, "POST")
        self.assertEqual(opener.calls[1].method, "POST")
        self.assertEqual(opener.calls[1].data, opener.calls[0].data)


def _task(code, state=3):
    return {"task_code": code, "title": code, "state": state,
            "complete_times": 1 if state == 3 else 0, "max_times": 1}


ALL_DONE_COMBINE = {
    "point_info": {"point": 123},
    "task_info": {
        "modules": [
            {"module_title": "福利任务",
             "common_task_item": [_task("bonus")]},
            {"module_title": "体验任务",
             "common_task_item": [_task("privilege")]},
            {"module_title": "日常任务",
             "common_task_item": [
                 _task("ogvwatchnew"), _task("animatetab"), _task("filmtab"),
                 _task("vipmallview"), _task("dress-view"),
             ]},
        ],
        "score_month": 10, "score_limit": 100,
    },
}


class StubClient:
    def __init__(self, sign_error=None):
        self.sign_error = sign_error
        self.sign_calls = 0
        self.privilege_calls = 0

    def nav(self):
        return {"code": 0, "data": {"isLogin": True, "uname": "测试账号",
                                    "vipStatus": 1, "vipType": 2}}

    def combine(self):
        return json.loads(json.dumps(ALL_DONE_COMBINE))

    def sign_status(self):
        self.sign_calls += 1
        if self.sign_error is not None:
            raise self.sign_error
        return {"code": 0, "data": {"three_day_sign": {"signed": True, "score": 5}}}

    def privileges(self):
        self.privilege_calls += 1
        return {"code": 0, "data": {"list": [{"type": 9, "state": 1}]}}


class RunStepIsolationTests(unittest.TestCase):
    def run_with(self, stub):
        logs = []
        vip = core.VipBigPoint(
            {**core.DEFAULT_CONFIG, "cookie_source": "manual", "cookie": "SESSDATA=x"},
            lambda level, msg: logs.append((level, msg)))
        with patch.object(core.VipBigPoint, "_client", return_value=stub), \
                patch.object(core.VipBigPoint, "_gap"), \
                patch.object(core, "save_state"):
            result = vip.run()
        return result, logs

    def test_non_risk_sign_failure_does_not_abort_following_steps(self):
        stub = StubClient(core.BiliError(
            "接口返回的不是 JSON（HTTP 502，text/html）：b'<html>'"))
        result, logs = self.run_with(stub)

        self.assertEqual(result["fail"], 1)
        self.assertGreaterEqual(stub.privilege_calls, 1)
        self.assertTrue(any(level == "error" and msg.startswith("签到：接口返回的不是 JSON（HTTP 502")
                            for level, msg in logs))
        self.assertTrue(any("经验已经兑换过了" in msg for _, msg in logs))

    def test_risk_control_in_a_step_stops_the_run_instead_of_hitting_more_endpoints(self):
        stub = StubClient(core.BiliRiskControl(
            "B站风控拦截（HTTP 412）：/x/vip/vip_center/sign_in/three_days_sign 返回了「错误号: 412」验证页"))
        with self.assertRaises(core.BiliRiskControl):
            self.run_with(stub)

        self.assertEqual(stub.sign_calls, 1)
        self.assertEqual(stub.privilege_calls, 0)


if __name__ == "__main__":
    unittest.main()
