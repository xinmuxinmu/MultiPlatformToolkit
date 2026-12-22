"""Local desktop requests avoid CA loading while HTTPS keeps verification."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from app.desktop.api import Request


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, status, data, content_type="application/json"):
        content = (json.dumps(data, ensure_ascii=False)
                   if content_type == "application/json" else data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        if self.path == "/failure":
            self.reply(503, {"detail": "服务不可用"})
        elif self.path == "/business-failure":
            self.reply(200, {"code": 1, "data": "任务不可用"})
        elif self.path == "/text":
            self.reply(200, "本机响应", "text/plain")
        else:
            self.reply(200, {"ok": True, "path": self.path,
                             "header": self.headers.get("X-Test")})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.reply(200, {"ok": True, "received": json.loads(body)})


class DesktopApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join(timeout=5)

    def run_request(self, method, path, *, base_url=None, **kwargs):
        request = Request(base_url or self.base_url, method, path, **kwargs)
        results, errors, finished = [], [], []
        request.signals.result.connect(results.append)
        request.signals.error.connect(errors.append)
        request.signals.finished.connect(lambda: finished.append(True))
        request.run()
        self.assertEqual(finished, [True])
        return results, errors

    def test_http_success_skips_ca_loading_and_preserves_params_and_headers(self):
        with patch("ssl.create_default_context", side_effect=AssertionError("CA store loaded")):
            results, errors = self.run_request(
                "GET", "/success", params={"page": "2"}, headers={"X-Test": "local"})
        self.assertEqual(errors, [])
        self.assertEqual(results, [{"ok": True, "path": "/success?page=2", "header": "local"}])

    def test_post_preserves_json_body(self):
        results, errors = self.run_request("POST", "/submit", body={"name": "本机"})
        self.assertEqual(errors, [])
        self.assertEqual(results, [{"ok": True, "received": {"name": "本机"}}])

    def test_http_and_business_errors_keep_error_signals(self):
        for path, expected in (("/failure", "服务不可用"), ("/business-failure", "任务不可用")):
            with self.subTest(path=path):
                results, errors = self.run_request("GET", path)
                self.assertEqual(results, [])
                self.assertEqual(errors, [expected])

    def test_non_json_response_keeps_status_and_text(self):
        results, errors = self.run_request("GET", "/text")
        self.assertEqual(errors, [])
        self.assertEqual(results, [{"status": 200, "text": "本机响应"}])

    def test_absolute_request_scheme_controls_tls_verification(self):
        cases = (
            ("http://127.0.0.1:18000", "/state", False),
            ("https://example.test", "/state", True),
            ("http://127.0.0.1:18000", "https://example.test/state", True),
            ("https://example.test", "http://127.0.0.1:18000/state", False),
            ("https://example.test", "//other.test/state", True),
        )
        for base_url, path, verify in cases:
            with self.subTest(base_url=base_url, path=path), patch("app.desktop.api.httpx.Client") as client:
                client.return_value.__enter__.return_value.request.return_value = httpx.Response(
                    200, json={"ok": True})
                results, errors = self.run_request("GET", path, base_url=base_url)
                self.assertEqual(errors, [])
                self.assertEqual(results, [{"ok": True}])
                self.assertIs(client.call_args.kwargs["verify"], verify)
                self.assertIs(client.call_args.kwargs["trust_env"], False)

    def test_connection_error_still_reports_local_service_failure(self):
        with patch("app.desktop.api.httpx.Client") as client:
            client.return_value.__enter__.return_value.request.side_effect = httpx.ConnectError("offline")
            results, errors = self.run_request("GET", "/state")
        self.assertEqual(results, [])
        self.assertEqual(errors, ["无法连接本机 Python 服务，请检查服务状态和日志。"])


if __name__ == "__main__":
    unittest.main()
