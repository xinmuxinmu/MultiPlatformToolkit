"""Offline startup probes, without running the service or any account tasks."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import main


class RuntimeProbeTests(unittest.TestCase):
    def setUp(self):
        self.health = {"app": "MultiPlatformToolkit", "architecture": "python-native"}
        self.runtime = {"root": str(main.ROOT), "token": "expected-token", "mode": "headless"}

    def probe(self, health=None, runtime=None, *, status=200, body=None, url="http://127.0.0.1:18000"):
        responses = [
            SimpleNamespace(status=status, read=Mock(return_value=body if body is not None else json.dumps(
                self.health if health is None else health).encode("utf-8"))),
            SimpleNamespace(status=200, read=Mock(return_value=json.dumps(
                self.runtime if runtime is None else runtime).encode("utf-8"))),
        ]
        connection = Mock()
        connection.getresponse.side_effect = responses
        self.connection = connection
        with patch("http.client.HTTPConnection", return_value=connection) as factory:
            result = main.read_runtime(url)
        factory.assert_called_once_with("127.0.0.1", 18000, timeout=3)
        return result

    def test_valid_runtime_uses_one_plain_http_connection_and_closes_it(self):
        self.assertEqual(self.probe(), self.runtime)
        self.assertEqual(self.connection.request.call_args_list[0].args,
                         ("GET", "/api/desktop/health"))
        self.assertEqual(self.connection.request.call_args_list[1].args,
                         ("GET", "/api/desktop/runtime"))
        self.connection.close.assert_called_once()

    def test_health_identity_and_architecture_are_required(self):
        for field in ("app", "architecture"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "其他程序"):
                self.probe(health={**self.health, field: "different-service"})
            self.connection.close.assert_called_once()

    def test_missing_or_different_project_root_is_rejected(self):
        for root in (None, str(main.ROOT / "different-project")):
            with self.subTest(root=root), self.assertRaisesRegex(ValueError, "另一个项目"):
                self.probe(runtime={**self.runtime, "root": root})
            self.connection.close.assert_called_once()

    def test_http_failure_closes_connection_without_reading_runtime(self):
        with self.assertRaisesRegex(ValueError, "HTTP 503"):
            self.probe(status=503)
        self.assertEqual(self.connection.request.call_count, 1)
        self.connection.close.assert_called_once()

    def test_malformed_json_and_non_object_responses_are_rejected(self):
        with self.assertRaises(ValueError):
            self.probe(body=b"not-json")
        self.connection.close.assert_called_once()
        with self.assertRaisesRegex(ValueError, "有效的工具箱状态"):
            self.probe(health=[])
        self.connection.close.assert_called_once()

    def test_response_read_failure_still_closes_connection(self):
        connection = Mock()
        connection.getresponse.side_effect = TimeoutError("offline timeout")
        with patch("http.client.HTTPConnection", return_value=connection), self.assertRaises(TimeoutError):
            main.read_runtime("http://127.0.0.1:18000")
        connection.close.assert_called_once()

    def test_invalid_or_https_address_does_not_open_connection(self):
        for url in ("https://127.0.0.1:18000", "not-a-url"):
            with patch("http.client.HTTPConnection") as factory, self.assertRaises(ValueError):
                main.read_runtime(url)
            factory.assert_not_called()


class WaitReadyTests(unittest.TestCase):
    def setUp(self):
        self.thread = SimpleNamespace(is_alive=lambda: True)
        self.url = "http://127.0.0.1:18000"

    def test_waits_for_own_listener_then_verifies_http_token(self):
        server = SimpleNamespace(started=False)
        with (patch.object(main, "read_runtime", return_value={"token": "correct"}) as read,
              patch.object(main.time, "sleep") as sleep):
            def start_listener(_seconds):
                read.assert_not_called()
                server.started = True
            sleep.side_effect = start_listener
            self.assertTrue(main.wait_ready(self.url, "correct", self.thread, server=server))
        sleep.assert_called_once_with(.02)
        read.assert_called_once_with(self.url)

    def test_wrong_token_is_retried_until_correct_process_responds(self):
        with (patch.object(main, "read_runtime", side_effect=[{"token": "other"}, {"token": "correct"}]) as read,
              patch.object(main.time, "sleep") as sleep):
            self.assertTrue(main.wait_ready(self.url, "correct", self.thread))
        self.assertEqual(read.call_count, 2)
        sleep.assert_called_once_with(.15)

    def test_transient_probe_failure_is_retried(self):
        with (patch.object(main, "read_runtime", side_effect=[OSError("not listening"), {"token": "correct"}]),
              patch.object(main.time, "sleep")):
            self.assertTrue(main.wait_ready(self.url, "correct", self.thread))

    def test_unstarted_server_obeys_deadline_without_opening_socket(self):
        with (patch.object(main, "read_runtime") as read,
              patch.object(main.time, "monotonic", side_effect=[0, 0, 1]),
              patch.object(main.time, "sleep")):
            self.assertFalse(main.wait_ready(self.url, "correct", self.thread, timeout=.1,
                                             server=SimpleNamespace(started=False)))
        read.assert_not_called()

    def test_dead_service_thread_returns_without_probing(self):
        with patch.object(main, "read_runtime") as read:
            self.assertFalse(main.wait_ready(self.url, "correct", SimpleNamespace(is_alive=lambda: False)))
        read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
