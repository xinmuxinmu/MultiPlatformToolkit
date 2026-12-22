"""Offline coverage of the independently bound original-circle bridge."""
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import circle_checkin, core


class CircleCheckinTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.auth = self.home / "native.json"
        self.metadata = {"verified": True, "identity_match": True,
                         "account_id": "offline-circle", "uid": "555",
                         "cookies": [{"domain": "fandom.starplaylet.com",
                                      "name": "sessionid", "value": "private-circle-cookie"}],
                         "headers": {}, "common_params": {}}
        self.auth.write_text(json.dumps(self.metadata), encoding="utf-8")
        self.config = {**core.DEFAULT_CONFIG, "provider": "qishui",
                       "qishui_session_file": "", "qishui_execution_enabled": False,
                       "native_auth_file": str(self.auth), "qishui_artist_id": "123456",
                       "qishui_anchor_uid": "789012"}
        self.entry = {"source": "official_public_share_ssr", "fandom_id": "333333",
                      "music_aid": "123456", "page_path": "pages/fandom_detail/index"}
        for target, kwargs in (
            ("HOME", {"new": self.home}),
            ("load_config", {"side_effect": lambda: copy.deepcopy(self.config)}),
            ("shared_accounts", {"return_value": {"active": "unrelated", "accounts": [
                {"id": "offline-circle", "uid": "555"}, {"id": "unrelated", "uid": "888"}]}}),
            ("resolve_share_url", {"side_effect": lambda _: copy.deepcopy(self.entry)}),
            ("_http_credentials", {"side_effect": AssertionError("shared cookies read")}),
            ("_account_cookies", {"side_effect": AssertionError("shared cookies read")}),
        ):
            mocked = patch.object(core, target, **kwargs)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.requests = []

    def pinned(self):
        return circle_checkin.pin_config(core._effective_config(self.config))

    def snapshot(self, value=None):
        path = core._snapshot_path(self.config)
        if value is not None:
            core._write_json(path, value)
        return core._read_json(path, {})

    def responses(self, *, signed=False):
        now = datetime.now(timezone(timedelta(hours=8)))
        def meta(done):
            return {"status_code": 0, "fandom": {"fandom_id": "333333",
                    "user_join_status": 2 if done else 1,
                    "live_fans_club_info": {"anchor_uid": "789012"}}}
        def calendar(done):
            return {"status_code": 0, "fandom_id": "333333", "months": [{
                "year": now.year, "month": now.month,
                "days": [{"date": int(now.timestamp()), "type": 1 if done else 0}]}]}
        rows = [{"status_code": 0, "is_login": True}, meta(signed), calendar(signed)]
        return rows if signed else rows + [{"status_code": 0}, meta(True), calendar(True)]

    def run_http(self, *, responses=None, at_request=None, pinned=None,
                 cookie="sessionid=private-circle-cookie"):
        rows = self.responses() if responses is None else responses
        def handler(request):
            self.requests.append(request)
            self.assertEqual(request.url.host, "fandom.starplaylet.com")
            self.assertEqual(request.headers["cookie"], cookie)
            if at_request:
                at_request(request)
            value = rows.pop(0)
            if isinstance(value, Exception):
                raise value
            return httpx.Response(200, json=value)
        client = httpx.Client
        def offline_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return client(*args, **kwargs)
        with patch("httpx.Client", side_effect=offline_client):
            return core._perform_qishui(pinned or self.pinned(), "checkin")

    def shared_session(self, *, cookie="sessionid=shared-cookie",
                       account_id="shared-account", uid="777"):
        self.shared_credentials = {"cookies": [], "headers": {"Cookie": cookie},
                                   "source": "shared_account_session"}
        credential_patch = patch.object(core, "_http_credentials",
                                        side_effect=lambda config: copy.deepcopy(self.shared_credentials))
        credential_patch.start()
        self.addCleanup(credential_patch.stop)
        account_patch = patch.object(core, "shared_accounts", return_value={
            "active": account_id,
            "accounts": [{"id": account_id, "uid": uid, "status": "logged_in"}]})
        account_patch.start()
        self.addCleanup(account_patch.stop)

    def test_one_verified_circle_post_preserves_all_music_evidence(self):
        original = {"tasks": [{"id": "heat_checkin", "status": "去参与",
                                "progress": {"completed_num": 0, "total_num": 0}}],
                    "qishui": {"tracks": [{"id": "123"}], "intimacy": {"intimacy": 120}},
                    "http_probe": {"message": "music probe"},
                    "observed_at": "music-time", "http_observed_date": "music-date"}
        self.snapshot(original)
        result = self.run_http()
        self.assertTrue(result["verified"])
        self.assertEqual(result["operation"], "circle_checkin")
        self.assertEqual(sum(r.method == "POST" for r in self.requests), 1)
        after = self.snapshot()
        for key, value in original.items():
            self.assertEqual(after[key], value)
        self.assertTrue(after["circle_checkin"]["signed_today"])
        self.assertNotIn("private-circle-cookie", json.dumps(after))
        self.assertNotIn("offline-circle", json.dumps(after))
        self.assertNotIn("account_id", after["circle_checkin"]["probe"])

    def test_already_signed_only_reads(self):
        result = self.run_http(responses=self.responses(signed=True))
        self.assertTrue(result["verified"])
        self.assertEqual(result["status"], "already")
        self.assertEqual([r.method for r in self.requests], ["GET"] * 3)

    def test_shared_douyin_login_replaces_missing_legacy_binding(self):
        self.config["native_auth_file"] = ""
        self.shared_session()
        pinned = self.pinned()
        self.assertIn("_circle_checkin_scope", pinned)
        observed = circle_checkin.public_state(self.config)
        self.assertTrue(observed["available"])
        self.assertEqual(observed["source"], "shared_account_session")
        self.assertIn("抖音聊天", observed["message"])
        result = self.run_http(pinned=pinned, cookie="sessionid=shared-cookie")
        self.assertTrue(result["verified"])
        self.assertEqual(sum(r.method == "POST" for r in self.requests), 1)
        after = self.snapshot()
        self.assertEqual(after["circle_checkin"]["source"], "shared_account_session")
        self.assertEqual(after["circle_checkin"]["probe"]["credential_source"],
                         "shared_account_session")
        self.assertNotIn("shared-cookie", json.dumps(after))
        self.assertNotIn("shared-account", json.dumps(after))
        self.assertNotIn("account_id", after["circle_checkin"]["probe"])
        state = core.state()
        self.assertTrue(state["circle_checkin"]["available"])
        self.assertEqual(state["circle_checkin"]["source"], "shared_account_session")
        self.assertTrue(state["circle_checkin"]["result"]["verified"])

    def test_target_change_after_reads_is_stopped_when_using_shared_login(self):
        self.config["native_auth_file"] = ""
        self.shared_session()
        def change_after_calendar(request):
            if request.url.path.endswith("/calendar/"):
                self.config["qishui_anchor_uid"] = "999"
        result = self.run_http(at_request=change_after_calendar,
                               cookie="sessionid=shared-cookie")
        self.assertEqual(result["status"], "context_changed")
        self.assertEqual([r.method for r in self.requests], ["GET"] * 3)

    def test_missing_legacy_binding_and_no_shared_login_returns_diagnosis_without_http(self):
        self.config["native_auth_file"] = ""
        with patch.object(core, "shared_accounts", return_value={"active": "", "accounts": []}), \
                patch("modules.douyin_fans.http_client.fetch_circle") as fetch:
            observed = circle_checkin.public_state(self.config)
            self.assertFalse(observed["available"])
            self.assertIn("抖音聊天", observed["message"])
            with self.assertRaises(ValueError):
                self.pinned()
            pinned = circle_checkin.pin_config(core._effective_config(self.config), required=False)
            self.assertIn("_circle_checkin_unavailable", pinned)
            self.assertNotIn("_circle_checkin_scope", pinned)
            result = core._perform_qishui(pinned, "checkin")
        fetch.assert_not_called()
        self.assertEqual(result["status"], "circle_binding_unavailable")
        self.assertFalse(result["verified"])
        self.assertIn("抖音聊天", result["message"])
        self.assertEqual(self.snapshot()["circle_checkin"]["result"]["status"],
                         "circle_binding_unavailable")

    def test_ambiguous_shared_accounts_without_active_are_not_guessed(self):
        self.config["native_auth_file"] = ""
        with patch.object(core, "shared_accounts", return_value={"active": "", "accounts": [
                {"id": "first", "uid": "111", "status": "logged_in"},
                {"id": "second", "uid": "222", "status": "logged_in"}]}):
            observed = circle_checkin.public_state(self.config)
            self.assertFalse(observed["available"])
            self.assertIn("当前账号", observed["message"])

    def test_incomplete_shared_cookies_asks_for_relogin_without_http(self):
        self.config["native_auth_file"] = ""
        with patch.object(core, "shared_accounts", return_value={"active": "shared-account", "accounts": [
                {"id": "shared-account", "uid": "777", "status": "logged_in"}]}), \
                patch.object(core, "_http_credentials", return_value={
                    "cookies": [], "headers": {}, "source": "anonymous"}), \
                patch("modules.douyin_fans.http_client.fetch_circle") as fetch:
            pinned = circle_checkin.pin_config(core._effective_config(self.config), required=False)
            result = core._perform_qishui(pinned, "checkin")
        fetch.assert_not_called()
        self.assertEqual(result["status"], "circle_binding_unavailable")
        self.assertIn("登录 Cookie", result["message"])

    def test_shared_login_cookie_change_after_queue_never_dispatches(self):
        self.config["native_auth_file"] = ""
        self.shared_session()
        pinned = self.pinned()
        self.shared_credentials["headers"]["Cookie"] = "sessionid=changed-cookie"
        with patch("modules.douyin_fans.http_client.fetch_circle") as fetch:
            result = core._perform_qishui(pinned, "checkin")
        fetch.assert_not_called()
        self.assertEqual(result["status"], "circle_binding_changed")

    def test_public_state_surfaces_only_binding_diagnosis(self):
        self.config["native_auth_file"] = ""
        receipt = {"checked_at": "2026-12-02T00:00:00+08:00",
                   "observed_date": "2026-12-02",
                   "result": {"status": "circle_binding_unavailable", "verified": False,
                              "operation": "circle_checkin",
                              "message": "抖音聊天模块没有已登录的抖音账号。"}}
        with patch.object(core, "shared_accounts", return_value={"active": "", "accounts": []}):
            observed = circle_checkin.public_state(self.config, receipt)
            self.assertFalse(observed["available"])
            self.assertEqual(observed["result"]["status"], "circle_binding_unavailable")
            self.assertIn("抖音聊天", observed["message"])
            stale = {**receipt, "result": {**receipt["result"], "status": "success", "verified": True}}
            self.assertNotIn("result", circle_checkin.public_state(self.config, stale))

    def test_start_queues_daily_checkin_without_a_legacy_binding(self):
        self.config["native_auth_file"] = ""
        self.shared_session()
        worker = Mock()
        worker.is_alive.return_value = True
        worker.jobs = queue.Queue()
        with (patch.object(core, "_WORKER", worker), patch.object(core, "_BUSY", False),
              patch.object(core, "_LAST_RESULT", None), patch.object(core, "_LAST_RESULT_SCOPE", None)):
            self.assertTrue(core.start("checkin")["started"])
        action, queued, payload = worker.jobs.get_nowait()
        self.assertEqual(action, "checkin")
        self.assertEqual(queued["_circle_checkin_scope"], self.pinned()["_circle_checkin_scope"])
        self.assertNotIn("_circle_checkin_unavailable", queued)

    def test_wrong_share_artist_or_untrusted_source_never_sends_credentials(self):
        for key, value in (("music_aid", "999"), ("source", "capture_history"),
                           ("page_path", "unrelated/index"), ("fandom_id", "bad")):
            with self.subTest(key=key):
                self.entry[key], old = value, self.entry[key]
                with patch("modules.douyin_fans.http_client.fetch_circle") as fetch:
                    result = core._perform_qishui(self.pinned(), "checkin")
                fetch.assert_not_called()
                self.assertEqual(result["status"], "target_mismatch")
                self.entry[key] = old

    def test_native_session_change_after_queue_never_dispatches(self):
        pinned = self.pinned()
        self.metadata["cookies"][0]["value"] = "changed-cookie"
        self.auth.write_text(json.dumps(self.metadata), encoding="utf-8")
        with patch("modules.douyin_fans.http_client.fetch_circle") as fetch:
            result = core._perform_qishui(pinned, "checkin")
        fetch.assert_not_called()
        self.assertEqual(result["status"], "circle_binding_changed")

    def test_target_change_after_reads_is_stopped_at_post_boundary(self):
        def change_after_calendar(request):
            if request.url.path.endswith("/calendar/"):
                self.config["qishui_anchor_uid"] = "999"
        result = self.run_http(at_request=change_after_calendar)
        self.assertEqual(result["status"], "context_changed")
        self.assertEqual([r.method for r in self.requests], ["GET"] * 3)

    def test_unconfirmed_login_does_not_submit(self):
        rows = self.responses()[:3]
        rows[0] = {"status_code": 8, "is_login": False}
        result = self.run_http(responses=rows)
        self.assertFalse(result["verified"])
        self.assertEqual([r.method for r in self.requests], ["GET"] * 3)

    def test_post_transport_error_is_not_retried_or_reported_as_success(self):
        rows = self.responses()[:3] + [httpx.ReadTimeout("private-timeout-url")]
        result = self.run_http(responses=rows)
        self.assertFalse(result["verified"])
        self.assertEqual(sum(r.method == "POST" for r in self.requests), 1)
        self.assertNotIn("private-timeout-url", json.dumps(self.snapshot()))

    def test_state_uses_circle_date_and_never_adopts_music_date(self):
        self.run_http()
        previous = self.snapshot()
        previous["http_observed_date"] = "2000-01-01"
        self.snapshot(previous)
        self.assertTrue(core.state()["circle_checkin"]["result"]["verified"])
        self.assertTrue(core.state()["last_result"]["verified"])
        previous["http_observed_date"] = datetime.now(core._SHANGHAI).date().isoformat()
        previous["circle_checkin"]["observed_date"] = "2000-01-01"
        self.snapshot(previous)
        observed = core.state()
        self.assertFalse(observed["circle_checkin"]["result"]["verified"])
        self.assertFalse(observed["last_result"]["verified"])
        self.assertTrue(observed["circle_checkin"]["historical"])

    def test_rebinding_hides_previous_success_without_leaking_its_scope(self):
        self.run_http()
        self.metadata["cookies"][0]["value"] = "changed-cookie"
        self.auth.write_text(json.dumps(self.metadata), encoding="utf-8")
        observed = core.state()
        self.assertTrue(observed["circle_checkin"]["available"])
        self.assertNotIn("result", observed["circle_checkin"])
        self.assertFalse(observed["last_result"]["verified"])
        self.assertNotIn("_scope", observed["circle_checkin"])

    def test_music_refresh_preserves_independent_receipt(self):
        self.run_http()
        before = self.snapshot()["circle_checkin"]
        with patch("modules.douyin_fans.qishui.load_session", side_effect=ValueError("offline")):
            core._perform_qishui(self.config, "refresh")
        self.assertEqual(self.snapshot()["circle_checkin"], before)

    def test_start_queues_circle_without_qishui_login_or_execution_switch(self):
        worker = Mock()
        worker.is_alive.return_value = True
        worker.jobs = queue.Queue()
        with (patch.object(core, "_WORKER", worker), patch.object(core, "_BUSY", False),
              patch.object(core, "_LAST_RESULT", None), patch.object(core, "_LAST_RESULT_SCOPE", None)):
            self.assertTrue(core.start("checkin")["started"])
        action, queued, payload = worker.jobs.get_nowait()
        self.assertEqual(action, "checkin")
        self.assertEqual(queued["account_id"], "")
        self.assertEqual(queued["_circle_checkin_scope"], self.pinned()["_circle_checkin_scope"])
        self.assertFalse(queued["qishui_execution_enabled"])


if __name__ == "__main__":
    unittest.main()
