"""Offline selection privacy, live binding and durable share no-retry checks."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_share_jobs as jobs
from modules.douyin_fans.qishui import API_HOST, TASK_HOST


NOW = datetime(2026, 11, 29, 9, 30, tzinfo=timezone(timedelta(hours=8)))
ARTIST, ANCHOR, TRACK = "123456", "654321", "424242"
CONVERSATION, OTHER_CONVERSATION = "8000000000000000001", "8000000000000000002"
LABEL = "明确选择的离线测试会话"
SECRET = "offline-share-jobs-private-credential"
CARD_NAME = "Only the private live card contains this title"


def task_page(completed=1, total=2, *, date=None, observed=NOW.isoformat(), tasks=None, ok=True):
    return {"ok": ok, "app_context": "qishui", "observed_at": observed,
            "observed_date": date or NOW.date().isoformat(),
            "tasks": tasks if tasks is not None else [{"api_task_type": 11005,
                "progress": {"completed_num": completed, "total_num": total}}],
            "attempts": [{"method": "GET", "endpoint": "offline-share-task"}]}


class QishuiShareJobTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="qishui-share-jobs-offline-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = {"_session_scope": "a" * 64, "qishui_artist_id": ARTIST,
                       "qishui_anchor_uid": ANCHOR, "qishui_room_id": "0",
                       "qishui_session_file": "offline-session.json"}
        self.api = {"host": API_HOST, "headers": {"x-tt-token": SECRET}, "cookies": [], "common_params": {}}
        self.task = {"host": TASK_HOST, "headers": {"x-tt-token": SECRET}, "cookies": [], "common_params": {}}
        self.session = {"scope": "a" * 64, "services": {API_HOST: self.api, TASK_HOST: self.task}}
        self.content = {"artist": {"id": ARTIST, "anchor_uid": ANCHOR},
                        "tracks": [{"id": TRACK, "name": "离线测试歌曲", "artist_ids": [ARTIST]}],
                        "attempts": [{"method": "GET", "endpoint": "offline-live-artist"}]}
        self.recipients = {"available": True, "candidates": [
            {"conversation_id": CONVERSATION, "label": LABEL}],
            "attempts": [{"method": "POST", "endpoint": "offline-recipient-list"}]}
        self.card = {"music_id": TRACK, "music_name": CARD_NAME, "music_author_name": CARD_NAME,
                     "aweType": 8700, "music_cover": {"width": 0, "height": 0, "data_size": 0, "url_list": [""]}}
        self.track = {"available": True, "track": {"id": TRACK, "name": CARD_NAME, "artist_ids": [ARTIST]},
                      "card": self.card, "attempts": [{"method": "POST", "endpoint": "offline-live-media"}]}
        self.clock = self.patched(jobs, "_now", return_value=NOW)
        self.load = self.patched(jobs.qishui, "load_session", return_value=self.session)
        self.catalogue = self.patched(jobs.qishui, "fetch_content", return_value=self.content)
        self.tasks = self.patched(jobs.qishui_jobs, "_fetch_tasks", return_value=task_page())
        self.fetch_recipients = self.patched(jobs.qishui_share, "fetch_recipients", return_value=self.recipients)
        self.fetch_track = self.patched(jobs.qishui_share, "fetch_share_track", return_value=self.track)
        self.validate = self.patched(jobs.qishui_share, "validate_share", return_value=None)
        self.submit = self.patched(jobs.qishui_share, "submit_share", return_value={
            "accepted": True, "ambiguous": False,
            "attempts": [{"method": "POST", "endpoint": "offline-im-send"}]})

    def patched(self, target, name, **kwargs):
        manager = patch.object(target, name, **kwargs)
        value = manager.start()
        self.addCleanup(manager.stop)
        return value

    def prepare(self, config=None):
        out = jobs.prepare_share(self.config if config is None else config, journal_root=self.root)
        self.prepared = out["share_prepare"]
        return out

    def payload(self, number=1):
        return {"request_id": "offline-share-request-%04d" % number,
                "selection_id": self.prepared["selection_id"], "track_id": TRACK,
                "recipient_key": self.prepared["recipients"][0]["key"]}

    def execute(self, payload=None, *, config=None, recheck=False):
        return jobs.execute_share(self.config if config is None else config,
            self.payload() if payload is None else payload, journal_root=self.root, recheck=recheck)

    def job_paths(self):
        return list(self.root.rglob("share-job-*.json"))

    def records(self):
        return [json.loads(path.read_text(encoding="utf-8")) for path in self.job_paths()]

    def reset_network(self):
        for mock in (self.load, self.catalogue, self.tasks, self.fetch_recipients, self.fetch_track, self.validate, self.submit):
            mock.reset_mock()

    def test_prepare_returns_opaque_keys_and_private_scope_bound_selection(self):
        out = self.prepare()
        prepared = out["share_prepare"]
        self.assertTrue(prepared["available"])
        self.assertEqual(prepared["tracks"], [{"id": TRACK, "name": "离线测试歌曲"}])
        self.assertEqual(prepared["recipients"][0]["label"], LABEL)
        self.assertRegex(prepared["selection_id"], r"^[a-f0-9]{32}$")
        self.assertRegex(prepared["recipients"][0]["key"], r"^[a-f0-9]{32}$")
        self.assertNotEqual(prepared["selection_id"], prepared["recipients"][0]["key"])
        self.assertEqual(datetime.fromisoformat(prepared["expires_at"]) - datetime.fromisoformat(prepared["prepared_at"]), timedelta(minutes=5))
        public = json.dumps(out, ensure_ascii=False)
        for secret in (CONVERSATION, SECRET, CARD_NAME, "conversation_id", "card"):
            self.assertNotIn(secret, public)
        selection = json.loads(next(self.root.rglob("selection-*.json")).read_text(encoding="utf-8"))
        entry = selection["recipients"][prepared["recipients"][0]["key"]]
        self.assertEqual(entry["conversation_id"], CONVERSATION)
        self.assertNotIn(LABEL, json.dumps(selection, ensure_ascii=False))
        self.assertEqual(selection["scope"], jobs.qishui_jobs._scope(self.config))
        self.submit.assert_not_called()
        self.fetch_track.assert_not_called()

    def test_prepare_requires_pinned_lowercase_session_scope(self):
        for value in (None, "", "a" * 63, "A" * 64, "z" * 64):
            with self.subTest(scope=value):
                out = self.prepare({**self.config, "_session_scope": value})
                self.assertFalse(out["share_prepare"]["available"])
        self.load.assert_not_called()
        self.catalogue.assert_not_called()
        self.submit.assert_not_called()

    def test_prepare_requires_both_services_and_verified_artist_anchor(self):
        for missing in (API_HOST, TASK_HOST):
            with self.subTest(missing=missing):
                self.load.return_value = {"services": {host: row for host, row in self.session["services"].items() if host != missing}}
                self.assertFalse(self.prepare()["share_prepare"]["available"])
        self.load.return_value = self.session
        for key in ("id", "anchor_uid"):
            with self.subTest(artist_field=key):
                value = deepcopy(self.content); value["artist"][key] = "999"
                self.catalogue.return_value = value
                self.assertFalse(self.prepare()["share_prepare"]["available"])
        self.fetch_recipients.assert_not_called()
        self.submit.assert_not_called()

    def test_prepare_blocks_missing_duplicate_stale_invalid_or_complete_tasks(self):
        row = task_page()["tasks"][0]
        invalid = [task_page(ok=False), task_page(tasks=[]), task_page(tasks=[row, deepcopy(row)]),
                   task_page(2), task_page(-1), task_page(3), task_page(True), task_page("1"),
                   task_page(0, 0), task_page(observed=None),
                   task_page(observed=(NOW - timedelta(seconds=301)).isoformat())]
        for listed in invalid:
            with self.subTest(listed=listed["observed_at"]):
                self.tasks.return_value = listed
                self.assertFalse(self.prepare()["share_prepare"]["available"])
        self.fetch_recipients.assert_not_called()
        self.submit.assert_not_called()

    def test_prepare_discards_unnamed_personal_and_ambiguous_candidates(self):
        self.fetch_recipients.return_value = {"available": True, "candidates": [
            {"conversation_id": CONVERSATION, "label": LABEL},
            {"conversation_id": OTHER_CONVERSATION, "label": "同名"},
            {"conversation_id": "8000000000000000003", "label": "同名"},
            {"conversation_id": "8000000000000000004", "label": "重复身份一"},
            {"conversation_id": "8000000000000000004", "label": "重复身份二"},
            {"conversation_id": "8000000000000000005", "label": " "},
            {"user_id": "7000000000000000001", "label": "非会话对象"}]}
        out = self.prepare()
        self.assertTrue(out["share_prepare"]["available"])
        self.assertEqual([row["label"] for row in out["share_prepare"]["recipients"]], [LABEL])
        self.submit.assert_not_called()

    def test_prepare_journal_failure_clears_all_selection_fields(self):
        with patch.object(jobs.qishui_jobs, "_write", side_effect=OSError("offline denied")):
            out = self.prepare()
        prepared = out["share_prepare"]
        self.assertFalse(prepared["available"])
        for key in ("recipients", "tracks"):
            self.assertEqual(prepared[key], [])
        self.assertEqual(prepared["selection_id"], "")
        self.submit.assert_not_called()

    def test_valid_execute_revalidates_live_recipient_track_card_and_counter(self):
        self.prepare()
        self.reset_network()
        self.tasks.side_effect = [task_page(1), task_page(2)]
        out = self.execute()
        self.load.assert_called_once_with("offline-session.json", expected_scope="a" * 64)
        self.catalogue.assert_called_once_with(ARTIST, self.api)
        self.fetch_recipients.assert_called_once_with(self.api)
        self.fetch_track.assert_called_once_with(track_id=TRACK, artist_id=ARTIST, service=self.api)
        self.validate.assert_called_once_with(CONVERSATION, self.card)
        self.submit.assert_called_once_with(conversation_id=CONVERSATION, card=self.card, service=self.api)
        self.assertEqual(out["share_job"]["status"], "share_counter_increased")
        self.assertTrue(out["share_job"]["accepted"])
        self.assertTrue(out["share_job"]["task_counter_increased"])
        self.assertTrue(out["share_job"]["task_complete"])
        self.assertFalse(out["result"]["verified"])

    def test_selection_binds_track_key_session_and_target(self):
        self.prepare()
        invalid = [{**self.payload(1), "recipient_key": "f" * 32},
                   {**self.payload(2), "track_id": "999"},
                   {**self.payload(3), "selection_id": "f" * 32}]
        for payload in invalid:
            with self.subTest(field=payload["request_id"]):
                self.assertEqual(self.execute(payload)["share_job"]["status"], "share_blocked")
        for number, (key, value) in enumerate((("_session_scope", "b" * 64),
                ("qishui_artist_id", "777"), ("qishui_anchor_uid", "888")), 4):
            self.assertEqual(self.execute(self.payload(number), config={**self.config, key: value})["share_job"]["status"], "share_blocked")
        self.submit.assert_not_called()
        self.fetch_track.assert_not_called()

    def test_selection_expiry_future_time_and_date_change_block_before_live_reads(self):
        self.prepare()
        self.catalogue.reset_mock()
        for number, now in enumerate((NOW + timedelta(minutes=5), NOW - timedelta(seconds=1), NOW + timedelta(days=1)), 1):
            with self.subTest(now=now):
                self.clock.return_value = now
                self.assertEqual(self.execute(self.payload(number))["share_job"]["status"], "share_blocked")
        self.catalogue.assert_not_called()
        self.submit.assert_not_called()

    def test_expiry_is_checked_again_after_slow_live_card_fetch(self):
        self.prepare()
        def slow_card(**kwargs):
            self.clock.return_value = NOW + timedelta(minutes=5)
            return self.track
        self.fetch_track.side_effect = slow_card
        self.assertEqual(self.execute()["share_job"]["status"], "share_blocked")
        self.validate.assert_called_once()
        self.submit.assert_not_called()
        self.assertEqual(list(self.root.rglob("reserved-*.json")), [])

    def test_recipient_removal_name_drift_duplicate_name_or_identity_blocks(self):
        self.prepare()
        cases = [[], [{"conversation_id": CONVERSATION, "label": LABEL + "已改名"}],
                 [{"conversation_id": CONVERSATION, "label": LABEL}, {"conversation_id": OTHER_CONVERSATION, "label": LABEL}],
                 [{"conversation_id": CONVERSATION, "label": LABEL}, {"conversation_id": CONVERSATION, "label": "另一个名称"}]]
        for number, candidates in enumerate(cases, 1):
            with self.subTest(number=number):
                self.fetch_recipients.return_value = {"available": True, "candidates": candidates}
                self.assertEqual(self.execute(self.payload(number))["share_job"]["status"], "share_blocked")
        self.fetch_track.assert_not_called()
        self.submit.assert_not_called()

    def test_execute_requires_live_catalogue_ownership_and_card_ownership(self):
        self.prepare()
        invalid_content = deepcopy(self.content)
        invalid_content["tracks"][0]["artist_ids"] = ["999"]
        self.catalogue.return_value = invalid_content
        self.assertEqual(self.execute(self.payload(1))["share_job"]["status"], "share_blocked")
        self.catalogue.return_value = self.content
        invalid_tracks = [dict(self.track, available=False),
                          dict(self.track, track={"id": "999", "artist_ids": [ARTIST]}),
                          dict(self.track, track={"id": TRACK, "artist_ids": ["999"]})]
        for number, track in enumerate(invalid_tracks, 2):
            self.fetch_track.return_value = track
            self.assertEqual(self.execute(self.payload(number))["share_job"]["status"], "share_blocked")
        self.submit.assert_not_called()

    def test_adapter_card_validation_failure_prevents_reservation_and_post(self):
        self.prepare()
        self.validate.side_effect = ValueError("离线卡片校验失败")
        self.assertEqual(self.execute()["share_job"]["status"], "share_blocked")
        self.assertEqual(list(self.root.rglob("reserved-*.json")), [])
        self.submit.assert_not_called()

    def test_execute_preflight_rejects_invalid_today_counter_and_skips_complete(self):
        self.prepare()
        row = task_page()["tasks"][0]
        invalid = [task_page(tasks=[]), task_page(tasks=[row, deepcopy(row)]), task_page(True),
                   task_page(date="2026-11-28"), task_page(observed=(NOW - timedelta(seconds=301)).isoformat())]
        for number, listed in enumerate(invalid, 1):
            self.tasks.return_value = listed
            self.assertEqual(self.execute(self.payload(number))["share_job"]["status"], "share_blocked")
        self.tasks.return_value = task_page(2)
        out = self.execute(self.payload(99))
        self.assertEqual(out["share_job"]["status"], "share_not_needed")
        self.assertTrue(out["share_job"]["task_complete"])
        self.submit.assert_not_called()
        self.fetch_track.assert_not_called()

    def test_same_request_id_is_pure_lookup_and_cannot_change_payload(self):
        self.prepare()
        first = self.execute()
        self.reset_network()
        second = self.execute()
        self.assertEqual(first["share_job"], second["share_job"])
        for mock in (self.load, self.catalogue, self.tasks, self.fetch_recipients, self.fetch_track, self.submit):
            mock.assert_not_called()
        for key, value in (("recipient_key", "f" * 32), ("selection_id", "f" * 32), ("track_id", "999")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.execute({**self.payload(), key: value})

    def test_same_track_recipient_pair_is_reserved_across_request_and_selection_ids(self):
        self.prepare()
        self.execute()
        self.assertEqual(self.execute(self.payload(2))["share_job"]["status"], "share_blocked")
        self.prepare()
        self.assertEqual(self.execute(self.payload(3))["share_job"]["status"], "share_blocked")
        self.submit.assert_called_once()

    def test_timeout_or_ambiguous_success_never_reposts_the_pair(self):
        self.prepare()
        self.submit.side_effect = TimeoutError("offline timeout")
        out = self.execute()
        self.assertEqual(out["share_job"]["status"], "share_ambiguous")
        self.assertTrue(out["share_job"]["ambiguous"])
        self.assertFalse(out["share_job"]["accepted"])
        self.execute()
        self.execute(self.payload(2))
        self.submit.assert_called_once()

    def test_adapter_malformed_http_success_remains_ambiguous_and_no_repost(self):
        self.prepare()
        self.submit.return_value = {"accepted": False, "ambiguous": True,
                                    "attempts": [{"method": "POST", "http_status": 200}]}
        self.assertEqual(self.execute()["share_job"]["status"], "share_ambiguous")
        self.execute()
        self.execute(self.payload(2))
        self.submit.assert_called_once()

    def test_accepted_is_saved_before_failed_task_verification(self):
        self.prepare()
        observed_records = []
        def tasks_after_acceptance(*args, **kwargs):
            observed_records.append(self.records()[0])
            raise RuntimeError("offline task recheck failed")
        calls = 0
        def fetch(*args, **kwargs):
            nonlocal calls
            calls += 1
            return task_page() if calls == 1 else tasks_after_acceptance(*args, **kwargs)
        self.tasks.side_effect = fetch
        out = self.execute()
        self.assertEqual(len(observed_records), 1)
        self.assertTrue(observed_records[0]["accepted"])
        self.assertEqual(observed_records[0]["status"], "share_accepted")
        self.assertTrue(out["share_job"]["accepted"])
        self.assertIsNone(out["share_job"]["counter_after"])
        self.execute()
        self.submit.assert_called_once()

    def test_recheck_only_reads_task_service_without_catalogue_recipient_card_or_post(self):
        self.prepare()
        self.execute()
        self.reset_network()
        self.load.return_value = {"services": {TASK_HOST: self.task}}
        self.tasks.return_value = task_page(2)
        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.tasks.assert_called_once_with(self.config, self.task)
        for mock in (self.catalogue, self.fetch_recipients, self.fetch_track, self.validate, self.submit):
            mock.assert_not_called()
        self.assertTrue(out["share_job"]["task_counter_increased"])
        self.assertTrue(all(attempt["method"] == "GET" for attempt in out["attempts"]))

    def test_failed_recheck_session_preserves_accepted_receipt_and_journal_bytes(self):
        self.prepare()
        initial = self.execute()
        path = self.job_paths()[0]
        saved = path.read_bytes()
        for mock in (self.catalogue, self.tasks, self.fetch_recipients, self.fetch_track, self.validate):
            mock.reset_mock()
        self.load.side_effect = ValueError("离线复查会话无法确认")
        with patch.object(jobs.qishui_jobs, "_write") as write:
            out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.assertEqual(out["share_job"]["status"], initial["share_job"]["status"])
        self.assertTrue(out["share_job"]["accepted"])
        self.assertIn("复查", out["share_job"]["message"])
        self.assertEqual(path.read_bytes(), saved)
        write.assert_not_called()
        for mock in (self.catalogue, self.tasks, self.fetch_recipients, self.fetch_track, self.validate):
            mock.assert_not_called()
        self.submit.assert_called_once()

    def test_active_recheck_task_failure_preserves_preflight_and_dispatch_bytes(self):
        self.prepare()
        self.execute()
        path = self.job_paths()[0]
        template = json.loads(path.read_text(encoding="utf-8"))
        for mock in (self.catalogue, self.fetch_recipients, self.fetch_track, self.validate):
            mock.reset_mock()
        self.tasks.side_effect = OSError("离线任务读取失败")
        for stage in ("share_preflight", "share_dispatching"):
            with self.subTest(stage=stage):
                record = {**template, "status": stage, "accepted": False,
                          "ambiguous": stage == "share_dispatching", "message": "原始活动执行记录"}
                path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
                saved = path.read_bytes()
                with patch.object(jobs.qishui_jobs, "_write") as write:
                    out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
                self.assertEqual(out["share_job"]["status"], stage)
                self.assertFalse(out["share_job"]["accepted"])
                self.assertEqual(out["share_job"]["ambiguous"], record["ambiguous"])
                self.assertIn("复查", out["share_job"]["message"])
                self.assertEqual(path.read_bytes(), saved)
                write.assert_not_called()
        self.assertEqual(self.tasks.call_count, 5)  # prepare, create pre/post, and two read-only rechecks
        for mock in (self.catalogue, self.fetch_recipients, self.fetch_track, self.validate):
            mock.assert_not_called()
        self.submit.assert_called_once()

    def test_terminal_recheck_write_failure_keeps_receipt_without_blocked_rewrite(self):
        self.prepare()
        initial = self.execute()
        path = self.job_paths()[0]
        saved = path.read_bytes()
        for mock in (self.catalogue, self.fetch_recipients, self.fetch_track, self.validate):
            mock.reset_mock()
        self.tasks.return_value = task_page(2)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=OSError("离线复查写入失败")) as write:
            out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        write.assert_called_once()
        self.assertEqual(write.call_args.args[1]["status"], "share_counter_increased")
        self.assertEqual(out["share_job"]["status"], initial["share_job"]["status"])
        self.assertTrue(out["share_job"]["accepted"])
        self.assertIn("复查", out["share_job"]["message"])
        self.assertEqual(path.read_bytes(), saved)
        for mock in (self.catalogue, self.fetch_recipients, self.fetch_track, self.validate):
            mock.assert_not_called()
        self.submit.assert_called_once()

    def test_unknown_or_other_scope_recheck_does_not_create_or_load(self):
        self.prepare()
        self.execute()
        self.reset_network()
        for config in (self.config, {**self.config, "_session_scope": "b" * 64},
                       {**self.config, "qishui_anchor_uid": "999"}):
            request = self.payload(2)["request_id"] if config is self.config else self.payload()["request_id"]
            with self.assertRaises(ValueError):
                self.execute({"request_id": request}, config=config, recheck=True)
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_cross_day_stale_and_out_of_order_counts_are_not_attributed(self):
        self.prepare()
        self.execute()
        for now, listed in ((NOW, task_page(2, observed=(NOW - timedelta(seconds=1)).isoformat())),
                (NOW, task_page(2, observed=(NOW - timedelta(seconds=301)).isoformat())),
                (NOW + timedelta(days=1), task_page(2, date="2026-11-30", observed=(NOW + timedelta(days=1)).isoformat()))):
            with self.subTest(observed=listed["observed_at"]):
                self.clock.return_value = now
                self.tasks.return_value = listed
                out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
                self.assertTrue(out["share_job"]["accepted"])
                for key in ("counter_after", "task_counter_increased", "task_complete"):
                    self.assertIsNone(out["share_job"][key])
        self.submit.assert_called_once()

    def test_selection_and_job_corruption_fail_closed(self):
        self.prepare()
        selection_path = next(self.root.rglob("selection-*.json"))
        selection_path.write_text("{invalid", encoding="utf-8")
        self.assertEqual(self.execute()["share_job"]["status"], "share_blocked")
        path = self.job_paths()[0]
        for bad in ("{invalid", "[]", "x" * 65537):
            path.write_text(bad, encoding="utf-8")
            with self.assertRaises(ValueError):
                self.execute()
        self.submit.assert_not_called()

    def test_unwritable_initial_job_blocks_all_network(self):
        self.prepare()
        self.reset_network()
        with patch.object(jobs.qishui_jobs, "_write", side_effect=OSError("offline denied")):
            with self.assertRaises(OSError):
                self.execute()
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_dispatch_write_failure_stops_before_post(self):
        self.prepare()
        original = jobs.qishui_jobs._write
        def fail_dispatch(path, value, **kwargs):
            if value.get("status") == "share_dispatching":
                raise OSError("offline journal failure")
            return original(path, value, **kwargs)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=fail_dispatch):
            self.assertEqual(self.execute()["share_job"]["status"], "share_blocked")
        self.submit.assert_not_called()

    def test_post_result_persistence_failure_and_dispatch_recheck_never_reposts(self):
        self.prepare()
        original = jobs.qishui_jobs._write
        def fail_accepted(path, value, **kwargs):
            if value.get("accepted") is True:
                raise OSError("offline result write failure")
            return original(path, value, **kwargs)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=fail_accepted):
            with self.assertRaises(OSError):
                self.execute()
        saved = self.records()[0]
        self.assertEqual(saved["status"], "share_dispatching")
        self.assertTrue(saved["ambiguous"])
        self.tasks.reset_mock()
        self.assertEqual(self.execute()["share_job"]["status"], "share_dispatching")
        self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.tasks.assert_called_once()
        self.assertEqual(self.records()[0], saved)
        self.execute(self.payload(2))
        self.submit.assert_called_once()

    def test_public_and_job_journal_omit_raw_recipient_card_and_credentials(self):
        prepared = self.prepare()
        out = self.execute()
        public = json.dumps([prepared, out], ensure_ascii=False)
        stored_jobs = "\n".join(path.read_text(encoding="utf-8") for path in self.job_paths())
        for secret in (CONVERSATION, SECRET, CARD_NAME, "conversation_id", "music_cover", "music_author_name"):
            self.assertNotIn(secret, public)
            self.assertNotIn(secret, stored_jobs)
        selections = "\n".join(path.read_text(encoding="utf-8") for path in self.root.rglob("selection-*.json"))
        self.assertNotIn(SECRET, selections)
        self.assertNotIn(CARD_NAME, selections)
        self.assertNotIn(LABEL, selections)

    def test_extra_raw_recipient_or_card_parameters_are_rejected_offline(self):
        self.prepare()
        self.reset_network()
        for key in ("conversation_id", "user_ids", "card", "content", "session_file", "transport"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.execute({**self.payload(), key: "not-accepted"})
        self.load.assert_not_called()
        self.submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
