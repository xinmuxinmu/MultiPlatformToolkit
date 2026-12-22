"""网易云任务核验、只读重试和点赞候选不足的回归测试。"""
from copy import deepcopy
import http.client
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.netease_fans import core


def mission(mid="one", *, current=0, total=1, kind="share", status="INIT"):
    return {
        "id": mid, "title": mid, "subtitle": "", "kind": kind,
        "current": current, "total": total, "status": status,
        "action": {"resource_id": "123"},
    }


class IsolatedCoreTests(unittest.TestCase):
    def setUp(self):
        # Every test isolates stores, including the state saved at the end of run().
        for name in ("load_config", "load_state", "load_liked"):
            patcher = patch.object(core, name, return_value={})
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        for name in ("save_config", "save_state", "save_liked"):
            patcher = patch.object(core, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        patcher = patch.object(core.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)
        self.logs = []

    def daily(self, cfg=None):
        return core.NeteaseFans(
            {"group_id": "group", **(cfg or {})},
            lambda level, message: self.logs.append((level, message)),
        )

    @staticmethod
    def client():
        client = Mock()
        client.group_detail.return_value = {"data": {"fansGroupInfo": {}}}
        client.my_detail.return_value = {
            "data": {"fansGroupMemberDetail": {"joined": True, "level": {}}}
        }
        return client


class NeteaseVerificationTests(IsolatedCoreTests):
    def run_daily(self, before, after, *, verified=True, retry=None, action_error=None):
        daily = self.daily({"mission_ids": [m["id"] for m in before or []]})
        client = self.client()
        reads = 0

        def snapshot(*_):
            nonlocal reads
            reads += 1
            return deepcopy(before if reads == 1 else retry)

        state = {
            "group": {"id": "group"}, "missions": deepcopy(after or []),
            "missions_verified": verified, "warn": "" if verified else "任务读取失败",
        }
        with (
            patch.object(daily, "_client", return_value=client),
            patch.object(daily, "_snapshot", side_effect=snapshot) as snapshots,
            patch.object(daily, "_do", return_value=True, side_effect=action_error) as action,
            patch.object(daily, "_sleep"),
            patch.object(daily, "refresh", return_value=state) as refresh,
        ):
            result = daily.run()
        return result, action, snapshots, refresh, client

    def test_final_refresh_recovers_the_logged_four_completed_and_one_partial(self):
        before = [mission(str(i), total=2 if i < 2 else 5 if i == 3 else 1)
                  for i in range(5)]
        after = [dict(m, current=m["total"], status="COMPLETED") for m in before]
        after[3].update(current=3, status="PROCESSING")
        result, action, _, refresh, client = self.run_daily(before, after)
        self.assertEqual((result["ok"], result["partial"], result["pending"], result["fail"]),
                         (4, 1, 0, 0))
        self.assertEqual(action.call_count, 5)
        refresh.assert_called_once_with(client=client)
        self.assertNotIn("提交后进度没变", str(self.logs))

    def test_failed_reads_leave_submitted_action_pending_without_reposting(self):
        before = [mission(total=2)]
        result, action, snapshots, _, _ = self.run_daily(
            before, before, verified=False)
        self.assertEqual((result["ok"], result["fail"], result["pending"]), (0, 0, 1))
        self.assertEqual(action.call_count, 1)
        self.assertGreater(snapshots.call_count, 1)
        self.assertNotIn("提交后进度没变", str(self.logs))

    def test_failed_refresh_can_recover_with_read_only_recheck(self):
        before = [mission()]
        after = [mission(current=1, status="COMPLETED")]
        result, action, _, _, _ = self.run_daily(
            before, before, verified=False, retry=after)
        self.assertEqual((result["ok"], result["fail"], result["pending"]), (1, 0, 0))
        self.assertEqual(action.call_count, 1)

    def test_successful_response_without_progress_is_pending(self):
        before = [mission()]
        result, action, _, _, _ = self.run_daily(before, before, retry=before)
        self.assertEqual((result["ok"], result["fail"], result["pending"]), (0, 0, 1))
        self.assertEqual(action.call_count, 1)

    def test_missing_mission_is_pending_instead_of_zero_progress_failure(self):
        result, action, _, _, _ = self.run_daily([mission()], [], retry=[])
        self.assertEqual((result["ok"], result["fail"], result["pending"]), (0, 0, 1))
        self.assertEqual(action.call_count, 1)

    def test_partial_progress_is_not_counted_as_completed(self):
        result, _, _, _, _ = self.run_daily(
            [mission(total=5)], [mission(current=3, total=5, status="PROCESSING")])
        self.assertEqual((result["ok"], result["partial"], result["fail"]), (0, 1, 0))

    def test_uncertain_submission_is_verified_instead_of_reposted(self):
        result, action, _, _, _ = self.run_daily(
            [mission()], [mission(current=1, status="COMPLETED")],
            action_error=core.SubmissionUncertain("connection closed after submission"))
        self.assertEqual((result["ok"], result["fail"], result["pending"]), (1, 0, 0))
        self.assertEqual(action.call_count, 1)

    def test_explicit_submission_error_remains_failure(self):
        result, action, _, _, _ = self.run_daily(
            [mission()], [mission()], action_error=core.FansError("business rejected"))
        self.assertEqual((result["ok"], result["fail"]), (0, 1))
        self.assertEqual(action.call_count, 1)

    def test_initial_read_failure_never_executes_actions(self):
        result, action, _, refresh, _ = self.run_daily(None, [], verified=False)
        self.assertTrue(result.get("error"))
        action.assert_not_called()
        refresh.assert_not_called()


class NeteaseRefreshTests(IsolatedCoreTests):
    def test_failed_group_and_member_reads_preserve_same_group_cached_details(self):
        self.load_state.return_value = {
            "group": {"id": "group", "name": "cached group", "board_id": "board"},
            "me": {"nickname": "cached member", "integral": 120, "level": "level 2"},
        }
        client = self.client()
        client.group_detail.side_effect = core.FansError("group offline")
        client.my_detail.side_effect = core.FansError("member offline")
        client.missions.return_value = {"data": {"normal": {"data": []}}}
        result = self.daily().refresh(client=client)
        self.assertEqual(result["group"]["name"], "cached group")
        self.assertEqual(result["group"]["board_id"], "board")
        self.assertEqual(result["me"]["nickname"], "cached member")
        self.assertEqual(result["me"]["integral"], 120)
        self.assertFalse(result["group_verified"])
        self.assertFalse(result["me_verified"])
        self.assertIn("group offline", result["warn"])
        self.assertIn("member offline", result["warn"])
        self.assertTrue(result["missions_verified"])

    def test_failed_refresh_preserves_only_same_group_missions_as_unverified(self):
        cached = {
            "group": {"id": "group"}, "missions": [mission(current=1)],
            "missions_verified": True, "fetched_at": 100,
        }
        self.load_state.return_value = deepcopy(cached)
        client = self.client()
        client.missions.side_effect = core.FansError("offline")
        result = self.daily().refresh(client=client)
        self.assertFalse(result["missions_verified"])
        self.assertEqual(result["missions"][0]["current"], 1)
        self.assertIs(result["missions"][0]["verified"], False)
        self.assertIn("offline", result["warn"])
        self.assertNotIn("verified", cached["missions"][0])
        self.save_state.assert_called()

    def test_failed_refresh_does_not_reuse_another_groups_tasks(self):
        self.load_state.return_value = {
            "group": {"id": "other"}, "missions": [mission(current=1)],
        }
        client = self.client()
        client.missions.side_effect = core.FansError("offline")
        result = self.daily().refresh(client=client)
        self.assertEqual(result["missions"], [])
        self.assertFalse(result["missions_verified"])

    def test_invalid_task_payload_is_unknown_and_valid_empty_list_is_verified(self):
        daily = self.daily()
        client = self.client()
        for response in ({"code": 200, "data": None},
                         {"code": 200, "data": {}},
                         {"code": 200, "data": {"normal": {"data": {}}}}):
            with self.subTest(response=response):
                client.missions.return_value = response
                self.assertIsNone(daily._snapshot(client, "group"))
        client.missions.return_value = {"code": 200, "data": {"normal": {"data": []}}}
        self.assertEqual(daily._snapshot(client, "group"), [])
        result = daily.refresh(client=client)
        self.assertTrue(result["missions_verified"])
        self.assertEqual(result["missions"], [])


class NeteaseTransportTests(IsolatedCoreTests):
    def test_comment_disconnect_is_uncertain_and_never_retried(self):
        client = core.Client("MUSIC_U=test-only", "fixed-device")
        with patch.object(core, "_post", side_effect=
                          http.client.RemoteDisconnected("closed")) as post:
            with self.assertRaises(core.SubmissionUncertain):
                client.comment_song("R_SO_4_123", "test comment")
        self.assertEqual(post.call_count, 1)

    def test_non_json_write_response_is_uncertain_without_reposting(self):
        client = core.Client("MUSIC_U=test-only", "fixed-device")
        with patch.object(core, "_post", return_value=(502, "<html>upstream unavailable</html>")) as post:
            with self.assertRaises(core.SubmissionUncertain):
                client.publish_note("title", "body", "board", "group")
        self.assertEqual(post.call_count, 1)

    def test_read_only_endpoints_retry_a_disconnect(self):
        for method in ("missions", "group_detail", "my_detail", "feed"):
            with self.subTest(method=method):
                client = core.Client("MUSIC_U=test-only", "fixed-device")
                with patch.object(core, "_post", side_effect=[
                    http.client.RemoteDisconnected("closed"), (200, '{"code":200,"data":{}}'),
                ]) as post:
                    getattr(client, method)("group")
                self.assertEqual(post.call_count, 2)

    def test_writes_are_not_retried_when_server_may_have_accepted_them(self):
        for method, args in (
            ("publish_note", ("title", "body", "board", "group")),
            ("like_resource", ("thread", "group")),
            ("song_like", ("123",)),
            ("share_progress", ("123",)),
            ("play_progress", ("123",)),
        ):
            with self.subTest(method=method):
                client = core.Client("MUSIC_U=test-only", "fixed-device")
                with patch.object(core, "_post", side_effect=
                                  http.client.RemoteDisconnected("closed")) as post:
                    with self.assertRaises(core.SubmissionUncertain):
                        getattr(client, method)(*args)
                self.assertEqual(post.call_count, 1)


class NeteaseMultipleActionTests(IsolatedCoreTests):
    def test_second_play_failure_preserves_first_submission_for_verification(self):
        client = self.client()
        client.play_progress.side_effect = [None, core.FansError("second play rejected")]
        item = mission(total=2, kind="play")
        item["action"] = {"song_ids": ["1", "2"]}
        daily = self.daily()
        with patch.object(daily, "_sleep"):
            with self.assertRaises(core.SubmissionUncertain):
                daily._do(client, "play", item, "group", "board", "group name")
        self.assertEqual(client.play_progress.call_count, 2)
        self.assertEqual({call.args[0] for call in client.play_progress.call_args_list},
                         {"1", "2"})

    def test_second_publish_failure_preserves_first_submission_for_verification(self):
        client = self.client()
        client.publish_note.side_effect = [None, core.FansError("second note rejected")]
        client.upload_image.return_value = "pics-json"
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"fake-image"
        daily = self.daily({"publish_text": "test note body", "publish_title": "test title"})
        with (
            patch.object(core.urllib.request, "urlopen", return_value=response) as download,
            patch.object(daily, "_sleep"),
        ):
            with self.assertRaises(core.SubmissionUncertain):
                daily._do(client, "publish", mission(total=2, kind="publish"),
                          "group", "board", "group name", "https://example.invalid/avatar.jpg")
        download.assert_called_once()
        client.upload_image.assert_called_once_with(b"fake-image", "jpg")
        self.assertEqual(client.publish_note.call_count, 2)


class NeteaseLikeNotesTests(IsolatedCoreTests):
    @staticmethod
    def page(records, *, cursor="", more=False):
        return {"data": {"records": records, "page": {"cursor": cursor, "more": more}}}

    def test_paginates_and_deduplicates_until_required_number_is_submitted(self):
        daily = self.daily()
        client = self.client()
        self.load_liked.return_value = {"cached": 100}
        client.feed.side_effect = [
            self.page([
                {"threadId": "cached"}, {"threadId": "own", "owner": True},
                {"threadId": "A"}, {"threadId": "A"},
            ], cursor="50", more=True),
            self.page([
                {"threadId": "A"}, {"threadId": "already", "info": {"liked": True}},
                {"threadId": "B"}, {"threadId": "C"},
            ]),
        ]
        self.assertTrue(daily._like_notes(client, "group", 3))
        self.assertEqual([call.args[0] for call in client.like_resource.call_args_list],
                         ["A", "B", "C"])
        self.assertEqual(client.feed.call_count, 2)
        self.assertTrue(all(call.kwargs["size"] == 50 for call in client.feed.call_args_list))
        self.assertEqual(client.feed.call_args_list[-1].kwargs["cursor"], "50")

    def test_repeated_page_cursor_stops_without_repeating_a_like(self):
        client = self.client()
        client.feed.return_value = self.page([{"threadId": "A"}], cursor="50", more=True)
        self.assertTrue(self.daily()._like_notes(client, "group", 5))
        self.assertLessEqual(client.feed.call_count, 3)
        self.assertEqual(client.like_resource.call_count, 1)

    def test_candidate_shortage_reports_submitted_and_required_counts(self):
        client = self.client()
        client.feed.return_value = self.page([{"threadId": "A"}, {"threadId": "B"}])
        self.assertTrue(self.daily()._like_notes(client, "group", 5))
        self.assertEqual(client.like_resource.call_count, 2)
        self.assertTrue(any("2" in message and "5" in message for _, message in self.logs))

    def test_successful_likes_are_persisted_before_a_later_failure(self):
        client = self.client()
        client.feed.return_value = self.page([{"threadId": "A"}, {"threadId": "B"}])
        client.like_resource.side_effect = [None, core.FansError("rejected")]
        saved = []
        self.save_liked.side_effect = lambda value: saved.append(deepcopy(value))
        with self.assertRaises(core.FansError):
            self.daily()._like_notes(client, "group", 2)
        self.assertTrue(any("A" in value for value in saved))
        self.assertTrue(all("B" not in value for value in saved))

    def test_uncertain_like_is_cached_and_remaining_candidates_are_not_submitted(self):
        client = self.client()
        client.feed.return_value = self.page([{"threadId": "A"}, {"threadId": "B"}])
        client.like_resource.side_effect = core.SubmissionUncertain("closed")
        saved = []
        self.save_liked.side_effect = lambda value: saved.append(deepcopy(value))
        with self.assertRaises(core.SubmissionUncertain):
            self.daily()._like_notes(client, "group", 2)
        client.like_resource.assert_called_once_with("A", "group")
        self.assertTrue(any("A" in value for value in saved))
        self.assertTrue(all("B" not in value for value in saved))


class NeteaseTaskFinishTests(IsolatedCoreTests):
    def test_failed_pending_or_partial_task_never_logs_all_completed(self):
        for result in ({"error": "offline"}, {"fail": 1},
                       {"pending": 1}, {"partial": 1}):
            with self.subTest(result=result):
                task = core.Task()
                with patch.object(core.NeteaseFans, "run", return_value=deepcopy(result)):
                    task._run({})
                self.assertTrue(task.done)
                self.assertFalse(task.running)
                self.assertNotIn("全部完成", str(task.logs))
                self.assertTrue(task.logs[-1]["m"])


if __name__ == "__main__":
    unittest.main()
