"""Offline lifecycle and origin-boundary checks for Xingchi browser login."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch


SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_checkin import xingchi_login as login  # noqa: E402


ACCESS = "private-login-access"
REFRESH = "private-login-refresh"
PROFILE = {"id": 22, "username": "Xingchi user"}
PORT = 49123
PAGE_SOCKET = f"ws://127.0.0.1:{PORT}/devtools/page/owned-page"


def target(url=login.ORIGIN + "/dashboard", socket=PAGE_SOCKET):
    return {"id": "owned-page", "type": "page", "url": url,
            "webSocketDebuggerUrl": socket}


def evaluated(value):
    return {"result": {"result": {"value": value}}}


class XingchiLoginCaptureTests(unittest.TestCase):
    def test_capture_reads_only_the_exact_site_and_closes_its_socket(self):
        ws = MagicMock()
        ws.call.return_value = evaluated({
            "origin": login.ORIGIN, "auth_token": ACCESS, "refresh_token": REFRESH,
        })
        targets = [target("https://linux.do/oauth/authorize"), target()]
        with patch.object(login, "_http_json", side_effect=[targets, [target()]]), \
                patch.object(login, "_WS", return_value=ws) as websocket:
            credentials = login.XingchiLoginSession._capture(PORT)

        self.assertEqual(credentials, (ACCESS, REFRESH))
        websocket.assert_called_once_with(PAGE_SOCKET, timeout=3)
        ws.close.assert_called_once()
        call = ws.call.call_args
        self.assertEqual(call.args[0], "Runtime.evaluate")
        expression = call.args[1]["expression"]
        self.assertIn("location.origin !== 'https://api.xingchiapi.com'", expression)
        self.assertIn("localStorage.getItem('auth_token')", expression)
        self.assertIn("localStorage.getItem('refresh_token')", expression)
        for unexpected in ("fetch(", "XMLHttpRequest", "setItem(", "document.cookie"):
            self.assertNotIn(unexpected, expression)

    def test_foreign_and_deceptive_domains_are_never_opened_for_capture(self):
        urls = [
            "https://linux.do/oauth/authorize",
            "https://api.xingchiapi.com.attacker.invalid/dashboard",
            "https://api.xingchiapi.com@attacker.invalid/dashboard",
            "https://attacker@api.xingchiapi.com/dashboard",
            "http://api.xingchiapi.com/dashboard",
            "https://api.xingchiapi.com:444/dashboard",
            "https://api.xingchiapi.com:invalid/dashboard",
            "https://xingchiapi.com/dashboard",
            "chrome://newtab",
        ]
        with patch.object(login, "_http_json", return_value=[target(url) for url in urls]), \
                patch.object(login, "_WS") as websocket:
            self.assertIsNone(login.XingchiLoginSession._capture(PORT))
        websocket.assert_not_called()

    def test_capture_rejects_remote_or_unowned_debug_sockets(self):
        sockets = [
            "ws://attacker.invalid:49123/devtools/page/id",
            "ws://127.0.0.1:49124/devtools/page/id",
            "ws://127.0.0.1:49123/devtools/browser/id",
            "ws://private@127.0.0.1:49123/devtools/page/id",
            "ws://127.0.0.1:49123/devtools/page/id?forward=1",
            "ws://127.0.0.1:49123/devtools/page/id#private",
        ]
        with patch.object(login, "_http_json", return_value=[target(socket=s) for s in sockets]), \
                patch.object(login, "_WS") as websocket:
            self.assertIsNone(login.XingchiLoginSession._capture(PORT))
        websocket.assert_not_called()

    def test_navigation_between_listing_and_evaluation_cannot_yield_credentials(self):
        ws = MagicMock()
        ws.call.return_value = evaluated({
            "origin": "https://linux.do", "auth_token": ACCESS, "refresh_token": REFRESH,
        })
        with patch.object(login, "_http_json", return_value=[target()]), \
                patch.object(login, "_WS", return_value=ws):
            self.assertIsNone(login.XingchiLoginSession._capture(PORT))
        ws.close.assert_called_once()

    def test_navigation_after_evaluation_is_rechecked_before_credentials_return(self):
        ws = MagicMock()
        ws.call.return_value = evaluated({
            "origin": login.ORIGIN, "auth_token": ACCESS, "refresh_token": REFRESH,
        })
        with patch.object(login, "_http_json", side_effect=[
            [target()], [target("https://linux.do/oauth/authorize")],
        ]), patch.object(login, "_WS", return_value=ws):
            self.assertIsNone(login.XingchiLoginSession._capture(PORT))
        ws.close.assert_called_once()

    def test_missing_refresh_is_an_empty_value_and_invalid_tokens_are_rejected(self):
        for token, refresh, expected in (
            (ACCESS, "", (ACCESS, "")),
            ("", REFRESH, None),
            (ACCESS + "\n", REFRESH, None),
            (ACCESS, REFRESH + "\r", None),
            (123, REFRESH, None),
        ):
            with self.subTest(token=token, refresh=refresh):
                ws = MagicMock()
                ws.call.return_value = evaluated({
                    "origin": login.ORIGIN, "auth_token": token, "refresh_token": refresh,
                })
                with patch.object(login, "_http_json", return_value=[target()]), \
                        patch.object(login, "_WS", return_value=ws):
                    self.assertEqual(login.XingchiLoginSession._capture(PORT), expected)
                ws.close.assert_called_once()

    def test_verification_uses_only_an_identity_get_and_requires_a_valid_user_id(self):
        for value, expected in (
            (PROFILE, PROFILE),
            ({"id": "user-22"}, {"id": "user-22"}),
            ({"user_id": 22}, {"user_id": 22}),
            ({"id": 0}, None),
            ({"id": -1}, None),
            ({"id": True}, None),
            ({"id": ""}, None),
            ({"id": "   "}, None),
            ({"id": []}, None),
            ({"username": "missing-id"}, None),
        ):
            with self.subTest(value=value), patch.object(login.xingchi, "_request", return_value=value) as request:
                self.assertEqual(login.XingchiLoginSession._verify(ACCESS), expected)
                request.assert_called_once_with("/auth/me", ACCESS)
        for status in (401, 403):
            with self.subTest(status=status), patch.object(login.xingchi, "_request",
                    side_effect=login.xingchi._ApiError(status)):
                self.assertIsNone(login.XingchiLoginSession._verify(ACCESS))

    def test_verification_network_error_exposes_only_a_fixed_message(self):
        with patch.object(login.xingchi, "_request", side_effect=login.xingchi._ApiError()):
            with self.assertRaises(login._LoginError) as caught:
                login.XingchiLoginSession._verify(ACCESS)
        self.assertNotIn(ACCESS, str(caught.exception))
        self.assertNotIn(REFRESH, str(caught.exception))


class XingchiLoginLifecycleTests(unittest.TestCase):
    def worker(self, *, credentials=(ACCESS, REFRESH), valid=PROFILE, ticks=(0, 1, 2), proc_closed=False):
        """Build a worker whose browser, polling, verification and cleanup are offline."""
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(login.core, "BASE_DIR", Path(temp)))
        session = login.XingchiLoginSession()
        session._generation = 1
        session._state = {"stage": "launching", "msg": ""}
        event = session._cancel
        proc = MagicMock()
        proc.poll.return_value = 0 if proc_closed else None
        launched = stack.enter_context(patch.object(session, "_launch", return_value=proc))
        stack.enter_context(patch.object(session, "_read_port", return_value=PORT))
        capture = stack.enter_context(patch.object(session, "_capture", return_value=credentials))
        verify = stack.enter_context(patch.object(session, "_verify", return_value=valid))
        save = stack.enter_context(patch.object(session, "_save"))
        cleanup = stack.enter_context(patch.object(session, "_cleanup"))
        stack.enter_context(patch.object(event, "wait", return_value=False))
        stack.enter_context(patch.object(login.time, "monotonic", side_effect=ticks))
        return session, event, proc, launched, capture, verify, save, cleanup

    def test_success_verifies_before_saving_and_cleans_up_owned_browser(self):
        session, event, proc, _, _, verify, save, cleanup = self.worker()
        actions = []
        verify.side_effect = lambda token: actions.append("verify") or PROFILE
        save.side_effect = lambda token, refresh, profile: actions.append("save")
        session._run(1, event)
        self.assertEqual(actions, ["verify", "save"])
        verify.assert_called_once_with(ACCESS)
        save.assert_called_once_with(ACCESS, REFRESH, PROFILE)
        self.assertEqual(session.snapshot()["stage"], "success")
        self.assertEqual(cleanup.call_args.args[0], proc)
        self.assertTrue(cleanup.call_args.args[1].name.startswith("xingchi-login-"))
        self.assertNotIn(ACCESS, json.dumps(session.snapshot()))
        self.assertNotIn(REFRESH, json.dumps(session.snapshot()))

    def test_failed_verification_waits_then_expires_without_saving(self):
        session, event, _, _, _, verify, save, _ = self.worker(valid=None, ticks=(0, 1, 2, 301))
        session._run(1, event)
        self.assertEqual(session.snapshot()["stage"], "expired")
        verify.assert_called_once_with(ACCESS)
        save.assert_not_called()

    def test_timeout_before_capture_never_verifies_or_saves(self):
        session, event, _, _, capture, verify, save, cleanup = self.worker(ticks=(0, 301))
        session._run(1, event)
        self.assertEqual(session.snapshot()["stage"], "expired")
        capture.assert_not_called()
        verify.assert_not_called()
        save.assert_not_called()
        cleanup.assert_called_once()

    def test_timeout_during_verification_cannot_save_even_when_token_is_valid(self):
        session, event, _, _, _, verify, save, _ = self.worker(ticks=(0, 1, 301))
        session._run(1, event)
        verify.assert_called_once()
        save.assert_not_called()
        self.assertEqual(session.snapshot()["stage"], "expired")

    def test_cancel_before_worker_starts_never_opens_a_browser(self):
        session, event, _, launch, _, _, save, cleanup = self.worker()
        self.assertEqual(session.cancel()["stage"], "cancelled")
        session._run(1, event)
        launch.assert_not_called()
        save.assert_not_called()
        cleanup.assert_called_once_with(None, None)
        self.assertEqual(session.snapshot()["stage"], "cancelled")

    def test_cancel_during_verification_wins_the_save_race(self):
        session, event, _, _, _, verify, save, cleanup = self.worker()
        verify_started = threading.Event()
        verify_finished = threading.Event()

        def blocked_verification(token):
            verify_started.set()
            if not verify_finished.wait(2):
                raise AssertionError("verification was not released")
            return PROFILE

        verify.side_effect = blocked_verification
        worker = threading.Thread(target=session._run, args=(1, event))
        worker.start()
        try:
            self.assertTrue(verify_started.wait(2))
            self.assertEqual(session.cancel()["stage"], "cancelled")
        finally:
            verify_finished.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        save.assert_not_called()
        cleanup.assert_called_once()
        self.assertEqual(session.snapshot()["stage"], "cancelled")

    def test_replaced_worker_generation_cannot_save(self):
        session, event, _, _, _, verify, save, _ = self.worker()
        def replace_session(token):
            session._generation += 1
            return PROFILE
        verify.side_effect = replace_session
        session._run(1, event)
        save.assert_not_called()

    def test_unexpected_error_and_user_closed_browser_are_sanitized_and_cleaned(self):
        for closed in (False, True):
            with self.subTest(closed=closed):
                session, event, _, _, _, verify, save, cleanup = self.worker(proc_closed=closed)
                verify.side_effect = RuntimeError(ACCESS + REFRESH)
                session._run(1, event)
                snapshot = session.snapshot()
                self.assertEqual(snapshot["stage"], "error")
                self.assertNotIn(ACCESS, json.dumps(snapshot))
                self.assertNotIn(REFRESH, json.dumps(snapshot))
                save.assert_not_called()
                cleanup.assert_called_once()

    def test_start_rejects_a_second_worker_and_snapshot_is_an_independent_copy(self):
        session = login.XingchiLoginSession()
        fake_worker = MagicMock()
        fake_worker.is_alive.return_value = True
        with patch.object(login.threading, "Thread", return_value=fake_worker) as thread:
            self.assertTrue(session.start())
            self.assertFalse(session.start())
        thread.assert_called_once()
        fake_worker.start.assert_called_once()
        snapshot = session.snapshot()
        self.assertEqual(set(snapshot), {"stage", "msg"})
        snapshot["stage"] = "modified"
        self.assertEqual(session.snapshot()["stage"], "launching")

    def test_terminal_result_is_hidden_until_the_owned_worker_has_finished(self):
        for stage in ("success", "cancelled", "error", "expired"):
            with self.subTest(stage=stage):
                session = login.XingchiLoginSession()
                session._state = {"stage": stage, "msg": "terminal result"}
                owned_worker = MagicMock()
                owned_worker.is_alive.return_value = True
                session._thread = owned_worker
                snapshot = session.snapshot()
                self.assertEqual(snapshot["stage"], "verifying")
                self.assertIn("结束登录操作", snapshot["msg"])
                self.assertFalse(session.start())
                owned_worker.is_alive.return_value = False
                self.assertEqual(session.snapshot(), {"stage": stage, "msg": "terminal result"})
                next_worker = MagicMock()
                with patch.object(login.threading, "Thread", return_value=next_worker):
                    self.assertTrue(session.start())
                next_worker.start.assert_called_once()

    def test_success_is_reported_only_after_cleanup_then_the_next_login_can_start(self):
        session, event, _, _, _, _, save, cleanup = self.worker()
        cleanup_started = threading.Event()
        cleanup_finished = threading.Event()

        def blocked_cleanup(proc, profile):
            cleanup_started.set()
            if not cleanup_finished.wait(2):
                raise AssertionError("cleanup was not released")

        cleanup.side_effect = blocked_cleanup
        worker = threading.Thread(target=session._run, args=(1, event))
        session._thread = worker
        worker.start()
        try:
            self.assertTrue(cleanup_started.wait(2))
            save.assert_called_once_with(ACCESS, REFRESH, PROFILE)
            self.assertEqual(session.snapshot()["stage"], "verifying")
            self.assertFalse(session.start())
        finally:
            cleanup_finished.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(session.snapshot()["stage"], "success")
        next_worker = MagicMock()
        with patch.object(login.threading, "Thread", return_value=next_worker):
            self.assertTrue(session.start())
        next_worker.start.assert_called_once()

    def test_cancel_remains_busy_during_cleanup_without_persisting_credentials(self):
        session, event, _, _, capture, verify, save, cleanup = self.worker(ticks=(0, 1, 2))
        cleanup_started = threading.Event()
        cleanup_finished = threading.Event()
        capture.side_effect = lambda port: session.cancel() and None

        def blocked_cleanup(proc, profile):
            cleanup_started.set()
            if not cleanup_finished.wait(2):
                raise AssertionError("cleanup was not released")

        cleanup.side_effect = blocked_cleanup
        worker = threading.Thread(target=session._run, args=(1, event))
        session._thread = worker
        worker.start()
        try:
            self.assertTrue(cleanup_started.wait(2))
            self.assertEqual(session.snapshot()["stage"], "verifying")
            self.assertEqual(session.cancel()["stage"], "verifying")
            self.assertFalse(session.start())
            verify.assert_not_called()
            save.assert_not_called()
        finally:
            cleanup_finished.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(session.snapshot()["stage"], "cancelled")
        save.assert_not_called()

    def test_save_delegates_verified_identity_and_empty_refresh_to_the_account_store(self):
        safe_account = {"id": "22", "name": "Xingchi user", "enabled": True}
        with patch("modules.ai_checkin.xingchi_accounts.upsert", return_value=safe_account) as upsert, \
                patch.object(login.core, "save_config") as save_config:
            saved = login.XingchiLoginSession._save(ACCESS, "", PROFILE)
        self.assertEqual(saved, safe_account)
        upsert.assert_called_once_with(PROFILE, ACCESS, "")
        save_config.assert_not_called()

    def test_launch_uses_a_new_isolated_profile_and_ephemeral_loopback_port(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = Path(temp) / "xingchi-login-owned"
            with patch.object(login, "find_browser", return_value="chrome.exe"), \
                    patch.object(login.subprocess, "Popen") as popen:
                login.XingchiLoginSession._launch(profile)
        arguments = popen.call_args.args[0]
        self.assertIn(f"--user-data-dir={profile}", arguments)
        self.assertIn("--remote-debugging-port=0", arguments)
        self.assertIn("--remote-debugging-address=127.0.0.1", arguments)
        self.assertEqual(arguments[-1], login.LOGIN_URL)

    def test_debug_port_is_read_from_only_the_new_owned_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = Path(temp)
            (profile / "DevToolsActivePort").write_text(
                f"{PORT}\n/devtools/browser/owned-browser-id\n", encoding="utf-8",
            )
            proc = MagicMock()
            proc.poll.return_value = None
            with patch.object(login.time, "monotonic", return_value=0):
                self.assertEqual(login.XingchiLoginSession._read_port(
                    profile, proc, threading.Event(), 300), PORT)

    def test_cancelled_port_wait_never_reads_or_trusts_a_debug_port(self):
        event = threading.Event()
        event.set()
        proc = MagicMock()
        with tempfile.TemporaryDirectory() as temp, patch.object(login.time, "monotonic", return_value=0):
            self.assertIsNone(login.XingchiLoginSession._read_port(Path(temp), proc, event, 300))
        proc.poll.assert_not_called()

    def test_cleanup_removes_only_the_owned_profile_and_stops_only_the_owned_process(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            owned = base / "xingchi-login-owned"
            sibling = base / "normal-browser-profile"
            owned.mkdir()
            sibling.mkdir()
            (sibling / "keep.txt").write_text("keep", encoding="utf-8")
            proc = MagicMock()
            proc.poll.side_effect = [None, 0]
            with patch.object(login.core, "BASE_DIR", base), patch.object(login, "kill_browser") as stop:
                login.XingchiLoginSession._cleanup(proc, owned)
                login.XingchiLoginSession._cleanup(None, sibling)
            stop.assert_called_once_with(proc)
            self.assertFalse(owned.exists())
            self.assertTrue((sibling / "keep.txt").exists())

    def test_cleanup_keeps_an_active_profile_when_owned_browser_cannot_be_stopped(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            owned = base / "xingchi-login-owned"
            owned.mkdir()
            with patch.object(login.core, "BASE_DIR", base), \
                    patch.object(login.XingchiLoginSession, "_stop_browser", return_value=False):
                login.XingchiLoginSession._cleanup(MagicMock(), owned)
            self.assertTrue(owned.exists())


class XingchiTokenImportTests(unittest.TestCase):
    def finish(self, session):
        worker = session._thread
        self.assertIsNotNone(worker)
        worker.join(2)
        self.assertFalse(worker.is_alive())
        return session.snapshot()

    def test_import_verifies_identity_and_upserts_without_browser_or_checkin(self):
        session = login.XingchiLoginSession()
        safe = {"id": "xc_test", "name": "Xingchi user", "enabled": True}
        with patch.object(login.xingchi, "_request", return_value=PROFILE) as request, \
                patch("modules.ai_checkin.xingchi_accounts.upsert", return_value=safe) as upsert, \
                patch.object(session, "_launch") as launch, \
                patch.object(session, "_capture") as capture, \
                patch.object(session, "_cleanup") as cleanup:
            self.assertTrue(session.start_import("  Bearer " + ACCESS + "  ", "  " + REFRESH + "  "))
            snapshot = self.finish(session)
        request.assert_called_once_with("/auth/me", ACCESS)
        upsert.assert_called_once_with(PROFILE, ACCESS, REFRESH)
        launch.assert_not_called()
        capture.assert_not_called()
        cleanup.assert_not_called()
        self.assertEqual(snapshot["stage"], "success")
        self.assertNotIn(ACCESS, json.dumps(snapshot))
        self.assertNotIn(REFRESH, json.dumps(snapshot))

    def test_refresh_token_is_optional_and_never_used_to_refresh_during_import(self):
        session = login.XingchiLoginSession()
        with patch.object(login.xingchi, "_request", return_value=PROFILE) as request, \
                patch.object(session, "_save") as save:
            self.assertTrue(session.start_import(ACCESS))
            self.assertEqual(self.finish(session)["stage"], "success")
        request.assert_called_once_with("/auth/me", ACCESS)
        save.assert_called_once_with(ACCESS, "", PROFILE)

    def test_invalid_credentials_do_not_start_a_worker(self):
        for token, refresh in (
            ("", ""), (None, ""), (123, ""), ("Bearer ", ""),
            (ACCESS + "\n", REFRESH), (ACCESS, None),
            (ACCESS, REFRESH + "\r"), ("x" * 32769, ""),
        ):
            with self.subTest(token=token, refresh=refresh):
                session = login.XingchiLoginSession()
                with patch.object(login.threading, "Thread") as thread:
                    self.assertFalse(session.start_import(token, refresh))
                thread.assert_not_called()
                self.assertEqual(session.snapshot()["stage"], "error")
                self.assertNotIn(ACCESS, json.dumps(session.snapshot()))
                self.assertNotIn(REFRESH, json.dumps(session.snapshot()))

    def test_expired_or_unidentified_token_never_saves(self):
        for payload in ({}, {"id": 0}, {"id": True}):
            with self.subTest(payload=payload):
                session = login.XingchiLoginSession()
                with patch.object(login.xingchi, "_request", return_value=payload), \
                        patch.object(session, "_save") as save:
                    self.assertTrue(session.start_import(ACCESS, REFRESH))
                    snapshot = self.finish(session)
                self.assertEqual(snapshot["stage"], "error")
                save.assert_not_called()
        for status in (401, 403):
            with self.subTest(status=status):
                session = login.XingchiLoginSession()
                with patch.object(login.xingchi, "_request",
                                  side_effect=login.xingchi._ApiError(status)), \
                        patch.object(session, "_save") as save:
                    self.assertTrue(session.start_import(ACCESS, REFRESH))
                    snapshot = self.finish(session)
                self.assertEqual(snapshot["stage"], "error")
                save.assert_not_called()

    def test_active_browser_or_import_worker_rejects_another_import(self):
        session = login.XingchiLoginSession()
        session._state = {"stage": "waiting", "msg": "existing operation"}
        worker = MagicMock()
        worker.is_alive.return_value = True
        session._thread = worker
        with patch.object(login.threading, "Thread") as thread:
            self.assertFalse(session.start_import(ACCESS, REFRESH))
            self.assertFalse(session.start_import(None, None))
        thread.assert_not_called()
        self.assertEqual(session.snapshot(), {"stage": "waiting", "msg": "existing operation"})

    def test_cancel_during_import_verification_prevents_save(self):
        session = login.XingchiLoginSession()
        entered, release = threading.Event(), threading.Event()

        def verify(token):
            entered.set()
            if not release.wait(2):
                raise AssertionError("verification was not released")
            return PROFILE

        with patch.object(session, "_verify", side_effect=verify), \
                patch.object(session, "_save") as save, \
                patch.object(session, "_launch") as launch:
            self.assertTrue(session.start_import(ACCESS, REFRESH))
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(session.cancel()["stage"], "verifying")
            finally:
                release.set()
                snapshot = self.finish(session)
        self.assertEqual(snapshot["stage"], "cancelled")
        save.assert_not_called()
        launch.assert_not_called()

    def test_unexpected_verify_or_save_exception_does_not_leak_credentials(self):
        for failed_phase in ("verify", "save"):
            with self.subTest(failed_phase=failed_phase):
                session = login.XingchiLoginSession()
                error = RuntimeError(ACCESS + " " + REFRESH)
                with patch.object(session, "_verify", return_value=PROFILE,
                                  side_effect=error if failed_phase == "verify" else None), \
                        patch.object(session, "_save",
                                     side_effect=error if failed_phase == "save" else None):
                    self.assertTrue(session.start_import(ACCESS, REFRESH))
                    snapshot = self.finish(session)
                self.assertEqual(snapshot["stage"], "error")
                self.assertNotIn(ACCESS, json.dumps(snapshot))
                self.assertNotIn(REFRESH, json.dumps(snapshot))

    def test_import_timeout_or_replaced_generation_cannot_save(self):
        for expired in (True, False):
            with self.subTest(expired=expired):
                session = login.XingchiLoginSession()
                session._generation = 1
                event = session._cancel

                def verify(token):
                    if not expired:
                        session._generation += 1
                    return PROFILE

                with patch.object(session, "_verify", side_effect=verify), \
                        patch.object(session, "_save") as save, \
                        patch.object(login.time, "monotonic", side_effect=(0, 301 if expired else 1)):
                    session._run_import(1, event, ACCESS, REFRESH)
                save.assert_not_called()
                if expired:
                    self.assertEqual(session.snapshot()["stage"], "expired")


if __name__ == "__main__":
    unittest.main()
