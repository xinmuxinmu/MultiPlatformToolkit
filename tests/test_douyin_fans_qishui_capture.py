"""Synthetic offline capture fixtures; no account secrets or HTTP calls."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_capture as capture


ARTIST = "123456789"
ANCHOR = "87654321"
TRACK = "11111111"


def http(method, path, payload, *, request=None, query="", host="api3-lq.qishui.com", date="Sat, 28 Nov 2026 15:03:02 GMT", extra_headers="", status=200):
    request_body = json.dumps(request, ensure_ascii=False) if request is not None else ""
    return (f"Request\n{method} https://{host}{path}{query}\nHost: {host}\n"
            f"Content-Type: application/json\n{extra_headers}\n\n{request_body}\n"
            f"{'=' * 56}\nResponse\nHTTP/1.1 {status}\nDate: {date}\nContent-Type: application/json\n\n"
            + json.dumps(payload, ensure_ascii=False)).encode()


def tracks(artist=ARTIST, name="测试歌曲"):
    return http("POST", f"/luna/artists/{artist}/tracks", {"track_wrappers": [
        {"track": {"id": TRACK, "name": name, "duration": 203618, "preview": {"url": "https://invalid.test/private"}}}]})


def snapshot(completed=57, *, source=12, artist=ARTIST, anchor=ANCHOR, now=None, missing=False, day="Sat, 28 Nov 2026 15:03:02 GMT"):
    data = {"extra": {"artist_id": artist}, "club_info": {"anchor_id": anchor},
            "user_info": {"intimacy": 60, "level": 2, "nickname": "private-listener"}}
    if not missing:
        data["user_task"] = {"items": [{"task_type": 11003, "title": "听TA的歌20分钟",
            "description": "50亲密度/5分钟", "completed_num": completed, "total_num": 1200,
            "status": 2, "button": {"content": "去听歌", "schema": "secret://private"}}]}
    payload = {"status_code": 0, "data": data}
    if now is not None:
        payload["extra"] = {"now": now}
    return http("GET", "/webcast/fansclub/homepage/", payload, host="webcast.amemv.com",
                query=f"?source={source}&object_id={artist}&anchor_id={anchor}", date=day)


class QishuiCaptureTests(unittest.TestCase):
    def analyze(self, members, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "capture.zip"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
                for name, value in members:
                    zipped.writestr(name, value)
            return capture.analyze_capture(archive, **kwargs)

    def test_historical_snapshot_deduplicates_and_missing_does_not_clear(self):
        later = snapshot(650, day="Sat, 28 Nov 2026 15:07:15 GMT")
        out = self.analyze([("1_tracks.txt", tracks()), ("2_first.txt", snapshot()),
                            ("3_later.txt", later), ("4_duplicate.txt", later),
                            ("5_missing.txt", snapshot(source=15, missing=True, day="Sat, 28 Nov 2026 15:08:00 GMT")),
                            ("__MACOSX/._6_hidden.txt", b"ignored")])
        self.assertTrue(out["ok"])
        self.assertTrue(out["historical"])
        self.assertEqual(out["records"]["duplicates"], 1)
        self.assertEqual(out["records"]["eligible"], 5)
        self.assertEqual(out["records"]["task_snapshots"], 2)
        self.assertEqual(out["records"]["missing_task_snapshots"], 1)
        latest = out["latest_snapshot"]
        self.assertEqual(latest["observed_at"], "2026-11-28T23:07:15+08:00")
        self.assertEqual(latest["observed_date"], "2026-11-28")
        self.assertEqual(latest["tasks"][0]["id"], "listen")
        self.assertEqual(latest["tasks"][0]["progress"]["completed_num"], 650)
        self.assertEqual(latest["tasks"][0]["reward"], {"intimacy": 50, "count": 5, "unit": "分钟"})
        self.assertEqual(latest["intimacy"], {"intimacy": 60, "level": 2})
        self.assertEqual(out["tracks"], [{"id": TRACK, "name": "测试歌曲", "duration_ms": 203618}])
        self.assertNotIn("private-listener", json.dumps(out))

    def test_server_millisecond_time_wins_over_filename_and_http_date(self):
        out = self.analyze([("99_tracks.txt", tracks()),
                            ("50_latest.txt", snapshot(650, now=1795878435000)),
                            ("100_old.txt", snapshot(57, now=1795878182000, day="Sun, 29 Nov 2026 15:03:02 GMT"))])
        self.assertEqual(out["latest_snapshot"]["tasks"][0]["progress"]["completed_num"], 650)
        self.assertEqual(out["latest_snapshot"]["observed_time_source"], "extra.now")

    def test_ambiguous_targets_fail_closed_and_explicit_target_filters(self):
        members = [("1_tracks.txt", tracks()), ("2_other.txt", tracks("22222222", name="其他歌手曲目")),
                   ("3_snap.txt", snapshot()), ("4_other_snap.txt", snapshot(900, artist="22222222"))]
        out = self.analyze(members)
        self.assertFalse(out["ok"])
        self.assertEqual(out["snapshots"], [])
        out = self.analyze(members, artist_id=ARTIST, anchor_uid=ANCHOR)
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["snapshots"]), 1)
        self.assertEqual(out["tracks"][0]["name"], "测试歌曲")
        members.append(("5_other_anchor.txt", snapshot(900, anchor="33333333")))
        self.assertFalse(self.analyze(members, artist_id=ARTIST)["ok"])

    def test_user_info_is_not_a_target_artist_source(self):
        user = http("GET", "/luna/user/info", {"user": {"id": ARTIST, "artist_id": ARTIST}})
        self.assertFalse(self.analyze([("1_profile.txt", user), ("2_snap.txt", snapshot())])["ok"])

    def test_action_receipts_counted_without_exposing_content_or_completion(self):
        common = [("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot())]
        comment = http("POST", "/luna/comments/create", {"created_comment": "1234567890123456789", "comment_token": "private-response-token"},
                       request={"group_id": TRACK, "text": "private-comment-text", "reply_to_user_id": "private-recipient"})
        share = http("POST", "/luna/count/shared", {"status_info": {"log_id": "private-log"}}, request={"items": [{"item_id": TRACK}], "share_platform": "private-target"})
        play = http("POST", "/luna/action", {"status_info": {}}, request={"actions": [{"action_type": "play", "item_id": TRACK}]})
        out = self.analyze(common + [("3_comment.txt", comment), ("4_share.txt", share), ("5_play.txt", play), ("6_duplicate.txt", play)])
        self.assertEqual(out["actions"], {"play_requests": 1, "comment_create_receipts": 1, "share_receipts": 1})
        self.assertNotIn("private-", json.dumps(out))
        self.assertEqual(out["latest_snapshot"]["tasks"][0]["progress"]["completed_num"], 57)

    def test_coin_ack_separate_from_intimacy_task_and_tokens_not_returned(self):
        commerce = http("POST", "/luna/commerce/v2/commerce_info", {"treasure": {"tasks": {"601832": {"token": "private-coin-token"}}}})
        ack = http("POST", "/luna/treasure/business/ack_time", {"status_code": 0, "did_server_duration": 85769},
                   request={"task_id": "601832", "unique_id": "private-id", "total_play_duration": 85769, "incr_play_duration": 54014})
        out = self.analyze([("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot()), ("3_commerce.txt", commerce), ("4_ack.txt", ack)])
        self.assertTrue(out["coin_task"]["observed"])
        self.assertEqual(out["coin_task"]["domain"], "qishui_coin")
        self.assertEqual(out["coin_task"]["acknowledgements"][0]["did_server_duration"], 85769)
        self.assertEqual(out["latest_snapshot"]["tasks"][0]["progress"]["completed_num"], 57)
        self.assertNotIn("private-", json.dumps(out))

    def test_untrusted_headers_queries_and_task_text_never_leak(self):
        poisoned_track = tracks(name="private-cookie")
        marker = http("GET", "/luna/user/info", {"ignored": "private-body"}, query="?token=private-query", extra_headers="Cookie: sessionid=private-cookie\nX-Tt-Token: private-header\n")
        out = self.analyze([("1_tracks.txt", poisoned_track), ("2_snapshot.txt", snapshot()), ("3_marker.txt", marker)])
        text = json.dumps(out, ensure_ascii=False)
        for value in ("private-cookie", "private-header", "private-query", "private-body", "https://", "Cookie", "schema"):
            self.assertNotIn(value, text)

    def test_limits_and_malformed_archive_fail_without_partial_snapshots(self):
        base = [("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot())]
        for key, value in (("MAX_MEMBERS", 1), ("MAX_RECORD_BYTES", 16), ("MAX_TOTAL_BYTES", 32), ("MAX_COMPRESSION_RATIO", 1)):
            with self.subTest(limit=key), patch.object(capture, key, value):
                out = self.analyze(base)
                self.assertFalse(out["ok"])
                self.assertEqual(out["snapshots"], [])
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "bad.zip"
            archive.write_bytes(b"not a ZIP")
            self.assertFalse(capture.analyze_capture(archive)["ok"])

    def test_business_failure_and_mismatched_response_target_are_ignored(self):
        mismatch = snapshot().replace(b'"artist_id": "123456789"', b'"artist_id": "999999999"')
        error = snapshot().replace(b'"status_code": 0', b'"status_code": 8')
        out = self.analyze([("1_tracks.txt", tracks()), ("2_mismatch.txt", mismatch), ("3_error.txt", error)])
        self.assertFalse(out["ok"])
        self.assertIsNone(out["latest_snapshot"])

    def test_nonzero_business_receipt_and_nonstring_comment_are_not_counted(self):
        failed = http("POST", "/luna/count/shared", {"status_code": 8, "status_info": {}}, request={"items": [{"item_id": TRACK}]})
        comment = http("POST", "/luna/comments/create", {"created_comment": {"text": "private-comment"}}, request={"group_id": TRACK})
        out = self.analyze([("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot()), ("3_share.txt", failed), ("4_comment.txt", comment)])
        self.assertEqual(out["actions"]["share_receipts"], 0)
        self.assertEqual(out["actions"]["comment_create_receipts"], 0)
        for bad in ("failed", "0", "", "-1", 123456789):
            with self.subTest(created_comment=bad):
                invalid = http("POST", "/luna/comments/create", {"created_comment": bad}, request={"group_id": TRACK})
                result = self.analyze([("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot()), ("3_invalid.txt", invalid)])
                self.assertEqual(result["actions"]["comment_create_receipts"], 0)

    def test_source15_task_payload_cannot_override_source12(self):
        out = self.analyze([("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot(57)),
                            ("3_wrong_source.txt", snapshot(1200, source=15, day="Sat, 28 Nov 2026 15:08:00 GMT"))])
        self.assertEqual(out["latest_snapshot"]["tasks"][0]["progress"]["completed_num"], 57)
        self.assertEqual(out["records"]["missing_task_snapshots"], 1)

    def test_same_server_time_conflict_has_no_latest_and_unknown_time_not_latest(self):
        out = self.analyze([("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot(57)), ("999_snapshot.txt", snapshot(650))])
        self.assertTrue(out["ok"])
        self.assertEqual(out["latest_snapshot_status"], "ambiguous")
        self.assertIsNone(out["latest_snapshot"])
        out = self.analyze([("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot(57)),
                            ("999_unknown.txt", snapshot(650, day="invalid"))])
        self.assertEqual(out["latest_snapshot"]["tasks"][0]["progress"]["completed_num"], 57)

    def test_get_is_not_a_post_action_receipt(self):
        share = http("GET", "/luna/count/shared", {"status_info": {}}, request={"items": [{"item_id": TRACK}]})
        comment = http("GET", "/luna/comments/create", {"created_comment": "123456789"}, request={"group_id": TRACK})
        out = self.analyze([("1_tracks.txt", tracks()), ("2_snapshot.txt", snapshot()), ("3_share.txt", share), ("4_comment.txt", comment)])
        self.assertEqual(out["actions"]["share_receipts"], 0)
        self.assertEqual(out["actions"]["comment_create_receipts"], 0)

    def test_repeated_task_types_keep_distinct_normalized_row_ids(self):
        payload = {"status_code": 0, "data": {"user_task": {"items": [
            {"task_type": 11003, "completed_num": 57, "total_num": 1200},
            {"task_type": 11003, "completed_num": 10, "total_num": 1200},
            {"task_type": 11003, "completed_num": 20, "total_num": 1200},
        ]}}}
        captured = http("GET", "/webcast/fansclub/homepage/", payload, host="webcast.amemv.com",
                        query=f"?source=12&object_id={ARTIST}&anchor_id={ANCHOR}")
        out = self.analyze([("1_tracks.txt", tracks()), ("2_repeated.txt", captured)])
        self.assertEqual([task["id"] for task in out["latest_snapshot"]["tasks"]], ["listen", "listen_2", "listen_3"])


if __name__ == "__main__":
    unittest.main()
