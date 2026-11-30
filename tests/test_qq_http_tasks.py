"""HTTP visitor checks with urllib cookie/redirect handling and fake transport."""
from email.message import Message
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks.http_tasks import TaskHTTPError, visit_task_url


class FakeTransport(urllib.request.BaseHandler):
    handler_order = 100

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    def https_open(self, request):
        self.requests.append(request)
        item = self.routes.get(request.full_url)
        if item is None:
            raise AssertionError("Unexpected network request")
        if isinstance(item, Exception):
            raise item
        code, body, location = item
        headers = Message()
        headers["Content-Type"] = "text/html"
        if location:
            headers["Location"] = location
        response = addinfourl(io.BytesIO(body), headers, request.full_url, code)
        response.msg = "OK" if code == 200 else "Redirect"
        return response

    http_open = https_open


class TaskHTTPTests(unittest.TestCase):
    def setUp(self):
        self.real_build_opener = urllib.request.build_opener
        self.cookies = {"qqmusic_key": "offline-secret", "uin": "offline-account"}

    def run_visit(self, url, routes):
        self.transport = FakeTransport(routes)
        with patch("modules.qq_tasks.http_tasks.urllib.request.build_opener",
                   side_effect=lambda *handlers: self.real_build_opener(*handlers, self.transport)):
            return visit_task_url(url, self.cookies, "Offline QQ Tasks Test")

    def test_official_https_only_music_domains_get_cookies(self):
        for host, has_cookie in (("y.qq.com", True), ("u.y.qq.com", True),
                                 ("game.y.qq.com", True), ("qq.com", False),
                                 ("music.qq.com", False), ("weibo.com", False),
                                 ("m.weibo.cn", False)):
            url = "https://" + host + "/task"
            with self.subTest(host=host):
                result = self.run_visit(url, {url: (200, b"official content", None)})
                self.assertEqual(result, {"ok": True, "status": 200, "transport": "http"})
                request = self.transport.requests[0]
                self.assertEqual(bool(request.get_header("Cookie")), has_cookie)
                self.assertEqual(request.get_header("User-agent"), "Offline QQ Tasks Test")

    def test_invalid_scheme_port_userinfo_and_spoofed_hosts_never_request(self):
        for url in ("http://y.qq.com/", "https://y.qq.com:444/",
                    "https://user:password@y.qq.com/", "https://y.qq.com:invalid/",
                    "https://y.qq.com.evil.example/", "https://notqq.com/",
                    "https://weibo.com.evil.example/", "file:///C:/private",
                    "http://127.0.0.1/", "javascript:alert(1)",
                    "https://y.qq.com/" + chr(10) + "private",
                    "https://y.qq.com/" + chr(127) + "private"):
            with self.subTest(url=url), patch(
                    "modules.qq_tasks.http_tasks.urllib.request.build_opener") as build:
                with self.assertRaises(TaskHTTPError):
                    visit_task_url(url, self.cookies, "Offline Test")
                build.assert_not_called()

    def test_explicit_default_https_port_is_allowed(self):
        url = "https://y.qq.com:443/task"
        self.assertTrue(self.run_visit(url, {url: (200, b"ok", None)})["ok"])

    def test_cross_official_redirect_recalculates_cookie_scope(self):
        start = "https://y.qq.com/start?proof=private-proof"
        third_party = "https://weibo.com/task"
        finish = "https://game.y.qq.com/finish"
        self.run_visit(start, {start: (302, b"redirect", third_party),
                               third_party: (302, b"redirect", finish),
                               finish: (200, b"done", None)})
        self.assertEqual([request.full_url for request in self.transport.requests],
                         [start, third_party, finish])
        self.assertTrue(self.transport.requests[0].get_header("Cookie"))
        self.assertIsNone(self.transport.requests[1].get_header("Cookie"))
        self.assertTrue(self.transport.requests[2].get_header("Cookie"))

    def test_unofficial_insecure_and_local_redirects_stop_before_second_request(self):
        start = "https://y.qq.com/task?proof=private-proof"
        for destination in ("https://evil.example/steal", "http://y.qq.com/insecure",
                            "https://127.0.0.1/private", "https://y.qq.com:8443/",
                            "https://user:password@y.qq.com/private"):
            with self.subTest(destination=destination):
                with self.assertRaises(TaskHTTPError) as raised:
                    self.run_visit(start, {start: (302, b"redirect", destination)})
                self.assertEqual(len(self.transport.requests), 1)
                self.assertNotIn("private-proof", str(raised.exception))
                self.assertNotIn(destination, str(raised.exception))

    def test_redirect_loop_is_bounded_and_does_not_expose_authenticated_url(self):
        url = "https://y.qq.com/loop?proof=private-proof"
        with self.assertRaises(TaskHTTPError) as raised:
            self.run_visit(url, {url: (302, b"redirect", url)})
        self.assertLessEqual(len(self.transport.requests), 6)
        self.assertNotIn(url, str(raised.exception))
        self.assertNotIn("private-proof", str(raised.exception))

    def test_http_error_or_empty_page_is_not_success(self):
        url = "https://y.qq.com/task"
        for code, body in ((200, b""), (204, b""), (403, b"denied"), (500, b"error")):
            with self.subTest(code=code, body=body), self.assertRaises(TaskHTTPError):
                self.run_visit(url, {url: (code, body, None)})

    def test_network_exceptions_never_expose_url_cookie_or_raw_error(self):
        url = "https://y.qq.com/task?proof=private-proof"
        raw = "raw diagnostic " + url + " Cookie: offline-secret"
        for error in (urllib.error.URLError(raw), RuntimeError(raw)):
            with self.subTest(kind=type(error).__name__):
                with self.assertRaises(TaskHTTPError) as raised:
                    self.run_visit(url, {url: error})
                message = str(raised.exception)
                self.assertNotIn("private-proof", message)
                self.assertNotIn("offline-secret", message)
                self.assertNotIn("raw diagnostic", message)


if __name__ == "__main__":
    unittest.main()
