"""Offline startup probes, without running the service or any account tasks."""
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import main
_REPORT_STARTUP = main.report_startup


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

    def test_cancelled_wait_returns_without_probing_or_sleeping(self):
        cancelled = threading.Event()
        cancelled.set()
        with patch.object(main, "read_runtime") as read, patch.object(main.time, "sleep") as sleep:
            self.assertFalse(main.wait_ready(self.url, "correct", self.thread, cancelled=cancelled))
        read.assert_not_called()
        sleep.assert_not_called()

    def test_cancellation_while_waiting_for_listener_stops_next_iteration(self):
        cancelled = threading.Event()
        with (patch.object(main, "read_runtime") as read,
              patch.object(main.time, "sleep", side_effect=lambda _: cancelled.set()) as sleep):
            self.assertFalse(main.wait_ready(self.url, "correct", self.thread,
                                             server=SimpleNamespace(started=False), cancelled=cancelled))
        read.assert_not_called()
        sleep.assert_called_once_with(.02)


class FakeServer:
    """A real thread can wait on this server without opening a socket."""
    def __init__(self):
        self.started = False
        self.entered = threading.Event()
        self.exited = threading.Event()
        self._stop = threading.Event()
        self.run = Mock(side_effect=self._run)

    @property
    def should_exit(self):
        return self._stop.is_set()

    @should_exit.setter
    def should_exit(self, value):
        if value:
            self._stop.set()

    def _run(self):
        self.started = True
        self.entered.set()
        try:
            self._stop.wait(5)
        finally:
            self.exited.set()


class DesktopServiceTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.service = main.DesktopService("127.0.0.1", 18000, quiet=True)
        for name, value in (("existing_runtime", None),
                            ("create_server", (self.server, "new-process-token")),
                            ("read_runtime", {"token": "new-process-token"})):
            patcher = patch.object(main, name, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        patcher = patch.object(main.traceback, "print_exc")
        self.print_exc = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.stop_service)

    def stop_service(self):
        self.service.stop()
        self.service.join(timeout=3)

    def wait_finished(self):
        self.assertTrue(self.service.finished.wait(3), "startup worker did not finish")
        self.service.thread.join(timeout=1)
        self.assertFalse(self.service.thread.is_alive())

    def test_start_returns_while_environment_probe_runs_on_real_worker(self):
        entered, release = threading.Event(), threading.Event()
        worker_ids = []
        def blocked_probe(host, port):
            worker_ids.append(threading.get_ident())
            entered.set()
            release.wait(3)
            return None
        self.existing_runtime.side_effect = blocked_probe
        self.service.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertFalse(self.service.ready.is_set())
            self.assertFalse(self.service.finished.is_set())
            self.create_server.assert_not_called()
            self.assertNotEqual(worker_ids, [threading.get_ident()])
        finally:
            release.set()
        self.wait_finished()
        self.assertTrue(self.service.ready.is_set())
        self.create_server.assert_called_once_with("127.0.0.1", 18000, mode="desktop", quiet=True)

    def test_owned_server_requires_matching_runtime_token_before_ready(self):
        self.read_runtime.side_effect = [{"token": "other-process"}, {"token": "new-process-token"}]
        self.service.start()
        self.wait_finished()
        self.assertTrue(self.service.ready.is_set())
        self.assertEqual(self.service.error, "")
        self.assertEqual(self.read_runtime.call_count, 2)
        self.read_runtime.assert_called_with(self.service.url)
        self.assertTrue(self.server.entered.is_set())
        self.assertTrue(self.service.server_thread.is_alive())

    def test_starting_twice_reuses_the_same_worker_and_server(self):
        entered, release = threading.Event(), threading.Event()
        def blocked_probe(host, port):
            entered.set()
            release.wait(3)
            return None
        self.existing_runtime.side_effect = blocked_probe
        self.service.start()
        try:
            self.assertTrue(entered.wait(2))
            thread = self.service.thread
            self.service.start()
            self.assertIs(self.service.thread, thread)
        finally:
            release.set()
        self.wait_finished()
        self.service.start()
        self.assertIs(self.service.thread, thread)
        self.existing_runtime.assert_called_once()
        self.create_server.assert_called_once()
        self.server.run.assert_called_once()

    def test_probe_error_is_reported_and_never_imports_or_starts_service(self):
        self.existing_runtime.side_effect = RuntimeError("offline occupied port")
        self.service.start()
        self.wait_finished()
        self.assertFalse(self.service.ready.is_set())
        self.assertEqual(self.service.error, "offline occupied port")
        self.create_server.assert_not_called()
        self.print_exc.assert_called_once()

    def test_service_import_failure_is_reported_without_running_server(self):
        self.create_server.side_effect = ImportError("offline missing dependency")
        self.service.start()
        self.wait_finished()
        self.assertFalse(self.service.ready.is_set())
        self.assertEqual(self.service.error, "offline missing dependency")
        self.server.run.assert_not_called()

    def test_system_exit_during_server_creation_is_reported(self):
        self.create_server.side_effect = SystemExit("offline startup exited")
        self.service.start()
        self.wait_finished()
        self.assertFalse(self.service.ready.is_set())
        self.assertIn("offline startup exited", self.service.error)
        self.server.run.assert_not_called()

    def test_server_thread_failure_becomes_startup_error_instead_of_hanging(self):
        self.server.run.side_effect = SystemExit(7)
        # Errors in the service thread must be returned through controller state
        # rather than escaping to the interpreter's unhandled-thread hook.
        with patch.object(threading, "excepthook") as exception_hook:
            self.service.start()
            self.wait_finished()
            self.service.server_thread.join(timeout=1)
        exception_hook.assert_not_called()
        self.assertFalse(self.service.ready.is_set())
        self.assertEqual(self.service.error, "7")
        self.assertTrue(self.server.should_exit)

    def test_readiness_timeout_stops_owned_server_and_reports_error(self):
        with patch.object(main, "wait_ready", return_value=False) as wait_ready:
            self.service.start()
            self.wait_finished()
        self.assertFalse(self.service.ready.is_set())
        self.assertTrue(self.service.error)
        self.assertTrue(self.server.should_exit)
        self.assertIs(wait_ready.call_args.kwargs["cancelled"], self.service.cancelled)

    def test_headless_service_is_reused_without_creating_or_stopping_external_server(self):
        self.existing_runtime.return_value = {"mode": "headless", "token": "external-token"}
        self.service.start()
        self.wait_finished()
        self.assertTrue(self.service.ready.is_set())
        self.assertIsNone(self.service.server)
        self.assertIsNone(self.service.server_thread)
        self.service.stop()
        self.assertFalse(self.server.should_exit)
        self.create_server.assert_not_called()
        self.read_runtime.assert_not_called()

    def test_existing_desktop_runtime_is_rejected_without_starting_second_server(self):
        self.existing_runtime.return_value = {"mode": "desktop"}
        self.service.start()
        self.wait_finished()
        self.assertFalse(self.service.ready.is_set())
        self.assertTrue(self.service.error)
        self.create_server.assert_not_called()

    def test_stop_before_start_does_not_spawn_background_thread(self):
        self.service.stop()
        self.service.start()
        self.assertTrue(self.service.cancelled.is_set())
        self.assertIsNone(self.service.thread)
        self.existing_runtime.assert_not_called()

    def test_close_during_probe_prevents_later_service_creation(self):
        entered, release = threading.Event(), threading.Event()
        def blocked_probe(host, port):
            entered.set()
            release.wait(3)
            return None
        self.existing_runtime.side_effect = blocked_probe
        self.service.start()
        try:
            self.assertTrue(entered.wait(2))
            self.service.stop()
        finally:
            release.set()
        self.wait_finished()
        self.assertFalse(self.service.ready.is_set())
        self.assertEqual(self.service.error, "")
        self.create_server.assert_not_called()

    def test_close_during_service_import_prevents_later_server_run_and_schedule_restore(self):
        entered, release = threading.Event(), threading.Event()
        def blocked_create(*args, **kwargs):
            entered.set()
            release.wait(3)
            return self.server, "new-process-token"
        self.create_server.side_effect = blocked_create
        self.service.start()
        try:
            self.assertTrue(entered.wait(2))
            self.service.stop()
        finally:
            release.set()
        self.wait_finished()
        self.assertFalse(self.service.ready.is_set())
        self.assertEqual(self.service.error, "")
        self.assertTrue(self.server.should_exit)
        self.server.run.assert_not_called()
        self.assertIsNone(self.service.server_thread)

    def test_stop_after_startup_shuts_down_only_owned_server(self):
        self.service.start()
        self.wait_finished()
        self.assertTrue(self.service.ready.is_set())
        self.service.stop()
        self.service.join(timeout=2)
        self.assertTrue(self.server.should_exit)
        self.assertTrue(self.server.exited.is_set())
        self.assertFalse(self.service.server_thread.is_alive())


class MainLifecycleTests(unittest.TestCase):
    """Entry-point wiring with isolated modules and no QApplication or sockets."""
    def setUp(self):
        self.guard = Mock()
        self.service = SimpleNamespace(url="http://127.0.0.1:18999", error="", stop=Mock(), join=Mock())
        self.server = SimpleNamespace(run=Mock(), should_exit=False)
        self.available = Mock(return_value=True)
        self.run_app_window = Mock(return_value=0)
        modules = {"app.paths": SimpleNamespace(HOST="127.0.0.1", PORT=18999),
                   "app.qt_window": SimpleNamespace(available=self.available, run_app_window=self.run_app_window)}
        patchers = [patch.dict(sys.modules, modules), patch.dict(main.os.environ, {}, clear=True)]
        for name, value in (("DesktopService", self.service), ("existing_runtime", None),
                            ("create_server", (self.server, "unused-token")),
                            ("acquire_desktop", (Mock(), self.guard, False)),
                            ("report_startup", None)):
            patcher = patch.object(main, name, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.startup_status_finalized = main._STARTUP_STATUS_FINALIZED
        self.addCleanup(setattr, main, "_STARTUP_STATUS_FINALIZED", self.startup_status_finalized)

    def test_desktop_enters_window_before_service_initialization_and_always_cleans_up(self):
        self.run_app_window.return_value = 4
        self.assertEqual(main.main([]), 4)
        self.DesktopService.assert_called_once_with("127.0.0.1", 18999, quiet=False)
        self.existing_runtime.assert_not_called()
        self.create_server.assert_not_called()
        self.assertIs(self.run_app_window.call_args.kwargs["service"], self.service)
        self.assertIs(self.run_app_window.call_args.kwargs["on_close"], self.service.stop)
        self.service.stop.assert_called_once()
        self.service.join.assert_called_once()
        self.guard.close.assert_called_once()

    def test_window_ready_and_error_callbacks_preserve_startup_status_protocol(self):
        def window(*args, **kwargs):
            kwargs["on_shown"]()
            kwargs["on_ready"]()
            kwargs["on_error"]("offline service error")
            return 0
        self.run_app_window.side_effect = window
        self.assertEqual(main.main([]), 0)
        self.assertEqual([call.args[0] for call in self.report_startup.call_args_list], ["shown", "ready", "error"])
        self.assertEqual(self.report_startup.call_args.args, ("error", "offline service error"))

    def test_shown_status_is_terminal_and_later_callbacks_do_not_recreate_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "startup.json"
            with patch.dict(main.os.environ, {"APP_STARTUP_STATUS": str(path)}, clear=False):
                main._STARTUP_STATUS_FINALIZED = False
                self.assertTrue(_REPORT_STARTUP("shown", "窗口已显示"))
                shown = path.read_text(encoding="utf-8")
                path.unlink()
                self.assertFalse(_REPORT_STARTUP("ready", "服务已就绪"))
                self.assertFalse(path.exists())
                self.assertIn("shown", shown)

    def test_service_error_turns_window_exit_into_failure(self):
        self.service.error = "offline startup failed"
        self.assertEqual(main.main([]), 1)
        self.service.stop.assert_called_once()
        self.guard.close.assert_called_once()

    def test_window_construction_failure_still_stops_service_and_releases_single_instance(self):
        self.run_app_window.side_effect = RuntimeError("offline window failure")
        with self.assertRaisesRegex(RuntimeError, "offline window failure"):
            main.main([])
        self.service.stop.assert_called_once()
        self.service.join.assert_called_once()
        self.guard.close.assert_called_once()

    def test_existing_desktop_is_activated_without_creating_window_or_service(self):
        self.acquire_desktop.return_value = (Mock(), None, True)
        self.assertEqual(main.main([]), 0)
        self.DesktopService.assert_not_called()
        self.run_app_window.assert_not_called()
        self.create_server.assert_not_called()
        self.existing_runtime.assert_not_called()
        self.assertEqual(self.report_startup.call_args.args[0], "activated")

    def test_missing_qt_dependency_fails_before_service_or_single_instance_work(self):
        self.available.return_value = False
        with self.assertRaisesRegex(RuntimeError, "PySide6"):
            main.main([])
        self.DesktopService.assert_not_called()
        self.acquire_desktop.assert_not_called()
        self.create_server.assert_not_called()

    def test_headless_runs_service_synchronously_without_qt_or_desktop_controller(self):
        self.assertEqual(main.main(["--headless"]), 0)
        self.create_server.assert_called_once_with("127.0.0.1", 18999, mode="headless", quiet=False)
        self.server.run.assert_called_once()
        self.assertTrue(self.server.should_exit)
        self.available.assert_not_called()
        self.acquire_desktop.assert_not_called()
        self.DesktopService.assert_not_called()
        self.run_app_window.assert_not_called()

    def test_headless_existing_service_is_reused_without_creating_or_stopping_it(self):
        self.existing_runtime.return_value = {"mode": "headless"}
        with patch("builtins.print"):
            self.assertEqual(main.main(["--headless"]), 0)
        self.create_server.assert_not_called()
        self.assertFalse(self.server.should_exit)
        self.assertEqual(self.report_startup.call_args.args[0], "ready")

    def test_headless_keyboard_interrupt_still_requests_owned_service_shutdown(self):
        self.server.run.side_effect = KeyboardInterrupt
        self.assertEqual(main.main(["--headless"]), 0)
        self.assertTrue(self.server.should_exit)

    def test_no_schedule_is_applied_before_background_desktop_is_created(self):
        def controller(*args, **kwargs):
            self.assertEqual(main.os.environ.get("APP_DISABLE_SCHEDULES"), "1")
            return self.service
        self.DesktopService.side_effect = controller
        self.assertEqual(main.main(["--no-schedule"]), 0)
        self.DesktopService.assert_called_once()


if __name__ == "__main__":
    unittest.main()
