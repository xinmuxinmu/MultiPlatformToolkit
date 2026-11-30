"""Offline-only tests of the observed Luna conversation share template."""
import copy
import json
from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_share as share
from modules.douyin_fans.qishui import API_HOST, TASK_HOST


TRACK = "424242"
ARTIST = "313131"
CONVERSATION = "6000000000000000001"
OTHER_CONVERSATION = "6000000000000000002"
SECRET = "offline-share-cookie-value"
TOKEN = "offline-share-token-value"
NAME = "离线测试曲目"


def service():
    return {"host": API_HOST, "headers": {"Cookie": "sessionid=" + SECRET,
        "x-tt-token": TOKEN, "User-Agent": "Offline Luna client"}, "cookies": [],
        "common_params": {"channel": "appstore", "version_name": "21.8.0"}}


def card():
    # This is the observed captured template, not asserted author metadata.
    return {"music_id": TRACK, "music_author_name": NAME, "aweType": 8700,
            "music_cover": {"width": 0, "data_size": 0, "url_list": [""], "height": 0},
            "music_name": NAME}


def recipient(identifier=CONVERSATION, name="离线测试会话"):
    return {"user_artist_type": 3, "conversation_brief": {
        "id": identifier, "short_id": int(identifier), "type": 2, "name": name}}


def media_payload(track=TRACK, artist=ARTIST, name=NAME):
    return {"status_info": {"now": 1795917600}, "media": [{"id": track, "type": "track",
        "entity": {"track_wrapper": {"track": {"id": track, "name": name,
            "artists": [{"id": artist, "name": "离线歌手名称"}], "album": {}}}}}]}


class QishuiShareProtocolTests(unittest.TestCase):
    def transport(self, body, *, status=200, headers=None):
        self.seen = []
        def handler(request):
            self.seen.append(request)
            return httpx.Response(status, json=body, headers=headers)
        return httpx.MockTransport(handler)

    def recipients(self, body, *, status=200, headers=None):
        return share.fetch_recipients(service(), self.transport(body, status=status, headers=headers))

    def media(self, body, *, status=200, headers=None):
        return share.fetch_share_track(track_id=TRACK, artist_id=ARTIST, service=service(),
            transport=self.transport(body, status=status, headers=headers))

    def send(self, body=None, *, status=200, headers=None, selected=CONVERSATION, music=None):
        response = {"status_info": {"now": 1795917600}, "success_uids": [],
                    "success_conv_short_ids": [CONVERSATION]} if body is None else body
        return share.submit_share(conversation_id=selected, card=card() if music is None else music,
            service=service(), transport=self.transport(response, status=status, headers=headers))

    def assert_request(self, path, body):
        self.assertEqual(len(self.seen), 1)
        request = self.seen[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url.copy_with(query=None)), "https://" + API_HOST + path)
        self.assertEqual(dict(request.url.params), {"channel": "appstore", "version_name": "21.8.0",
            "aid": "8478", "app_name": "luna", "device_platform": "iphone"})
        self.assertEqual(request.headers["content-type"], "application/json; encoding=utf-8")
        self.assertNotIn("content-encoding", request.headers)
        self.assertEqual(request.headers["x-tt-token"], TOKEN)
        self.assertIn(SECRET, request.headers["cookie"])
        self.assertEqual(json.loads(request.content), body)

    def test_recipient_query_is_exact_and_only_conversations_are_candidates(self):
        rows = [recipient(), {"user_artist_type": 0, "user_brief": {
            "id": "7000000000000000001", "nickname": "离线个人用户", "sec_uid": "private-user"}},
            recipient(OTHER_CONVERSATION, "离线第二会话")]
        out = self.recipients({"status_info": {}, "user_list": rows})
        self.assert_request(share.RECIPIENTS_PATH, {"scene": "share", "count": 25})
        self.assertTrue(out["available"])
        self.assertEqual(out["candidates"], [{"conversation_id": CONVERSATION, "label": "离线测试会话"},
            {"conversation_id": OTHER_CONVERSATION, "label": "离线第二会话"}])
        self.assertNotIn("selected", out)
        self.assertNotIn("private-user", str(out))
        self.assertNotIn("7000000000000000001", str(out))
        self.assertNotIn(CONVERSATION, str(out["attempts"]))

    def test_empty_or_personal_only_list_is_available_without_a_default_target(self):
        for rows in ([], [{"user_brief": {"id": "7000000000000000001", "nickname": "离线个人用户"}}]):
            with self.subTest(rows=rows):
                out = self.recipients({"user_list": rows})
                self.assertTrue(out["available"])
                self.assertEqual(out["candidates"], [])

    def test_candidates_require_positive_short_ids_and_exact_conversation_type(self):
        rows = []
        for identifier in (None, True, 0, -1, "0", "01", "１", "9" * 33):
            row = recipient()
            row["conversation_brief"]["short_id"] = identifier
            rows.append(row)
        for kind in (None, True, "2", 1, 3):
            row = recipient()
            row["conversation_brief"]["type"] = kind
            rows.append(row)
        rows.append({**recipient(), "user_brief": {"id": "7000000000000000001"}})
        out = self.recipients({"user_list": rows})
        self.assertTrue(out["available"])
        self.assertEqual(out["candidates"], [])

    def test_candidate_names_are_sanitized_without_returning_auth_material(self):
        rows = [recipient(name="  离线\x00会话\n" + TOKEN + "  "),
                recipient(OTHER_CONVERSATION, "https://example.invalid/private")]
        out = self.recipients({"user_list": rows})
        self.assertEqual(out["candidates"], [{"conversation_id": CONVERSATION,
            "label": "离线会话[已隐藏]"}])
        self.assertNotIn(TOKEN, str(out))
        self.assertNotIn(SECRET, str(out))

    def test_duplicate_candidate_is_deduplicated_but_conflicting_labels_fail_closed(self):
        out = self.recipients({"user_list": [recipient(), recipient()]})
        self.assertEqual(len(out["candidates"]), 1)
        out = self.recipients({"user_list": [recipient(), recipient(name="离线不同名称")]})
        self.assertFalse(out["available"])
        self.assertEqual(out["candidates"], [])

    def test_recipient_response_requires_a_bounded_explicit_list_and_business_success(self):
        for body in ({}, {"user_list": None}, {"user_list": {}}, {"user_list": [None]},
                     {"user_list": [{}] * 201}, {"status_code": 8, "user_list": [recipient()]},
                     {"status_code": False, "user_list": [recipient()]},
                     {"status_info": {"code": 5}, "user_list": [recipient()]}):
            with self.subTest(body=str(body)[:80]):
                out = self.recipients(body)
                self.assertFalse(out["available"])
                self.assertEqual(out["candidates"], [])

    def test_fresh_media_request_and_observed_card_template_are_exact(self):
        out = self.media(media_payload())
        self.assert_request(share.MEDIA_PATH, {"scene": "comment_page_trackable", "scene_name": "",
            "media": [{"type": "track", "id": TRACK}], "queue_type": ""})
        self.assertTrue(out["available"])
        self.assertEqual(out["track"], {"id": TRACK, "name": NAME, "artist_ids": [ARTIST]})
        self.assertEqual(out["card"], card())
        self.assertNotEqual(out["card"]["music_author_name"], "离线歌手名称")
        self.assertEqual(out["card"]["music_author_name"], out["card"]["music_name"])
        self.assertEqual(out["card"]["music_cover"]["url_list"], [""])
        self.assertIsNone(share.validate_share(CONVERSATION, out["card"]))

    def test_media_does_not_copy_album_or_player_metadata_into_the_card(self):
        body = media_payload()
        track = body["media"][0]["entity"]["track_wrapper"]["track"]
        track["album"] = {"url_cover": {"urls": ["https://example.invalid/cover"]}}
        track["player_info"] = {"video_model": "private-player-data"}
        out = self.media(body)
        self.assertTrue(out["available"])
        self.assertEqual(out["card"], card())
        self.assertNotIn("example.invalid", str(out))
        self.assertNotIn("private-player-data", str(out))

    def test_wrong_track_artist_or_duplicate_media_prevents_card_creation(self):
        duplicate = media_payload()
        duplicate["media"] *= 2
        wrong_nested = media_payload()
        wrong_nested["media"][0]["entity"]["track_wrapper"]["track"]["id"] = "555555"
        for body in (media_payload(track="555555"), media_payload(artist="555555"), duplicate,
                     wrong_nested, {"media": []}, {"media": [None]}, {"media": [{}] * 51}):
            with self.subTest(body=str(body)[:100]):
                out = self.media(body)
                self.assertFalse(out["available"])
                self.assertEqual(out["track"], {})
                self.assertEqual(out["card"], {})

    def test_bad_artist_or_name_and_business_errors_do_not_yield_a_card(self):
        bad_artists = media_payload()
        bad_artists["media"][0]["entity"]["track_wrapper"]["track"]["artists"] = [True]
        for body in (bad_artists, media_payload(name=""), media_payload(name="bad\x00name"),
                     media_payload(name=TOKEN), {**media_payload(), "status_code": 7},
                     {**media_payload(), "status_code": None},
                     {**media_payload(), "status_info": {"error_code": 8}}):
            with self.subTest(body=str(body)[:100]):
                out = self.media(body)
                self.assertFalse(out["available"])
                self.assertEqual(out["card"], {})
                self.assertNotIn(TOKEN, str(out))

    def test_submit_exact_single_conversation_body_and_private_diagnostics(self):
        music = card()
        before = copy.deepcopy(music)
        out = self.send(music=music)
        self.assertEqual(music, before)
        self.assertEqual(len(self.seen), 1)
        sent = json.loads(self.seen[0].content)
        self.assertIs(type(sent["content"]), str)
        self.assertEqual(json.loads(sent["content"]), card())
        self.assert_request(share.SEND_PATH, {"scene": "share", "user_ids": [], "awe_type": 8700,
            "conv_short_ids": [CONVERSATION], "content": sent["content"], "msg_type": 87})
        self.assertTrue(out["accepted"])
        self.assertFalse(out["ambiguous"])
        self.assertIsNone(out["attempts"][0]["business_code"])
        for private in (CONVERSATION, TRACK, NAME, TOKEN, SECRET):
            self.assertNotIn(private, str(out))
        self.assertNotIn("task_complete", out)
        self.assertNotIn("receipt_id", out)

    def test_only_one_exact_string_conversation_and_explicit_empty_users_confirm_acceptance(self):
        cases = [{}, {"success_uids": []}, {"success_conv_short_ids": [CONVERSATION]},
                 {"success_uids": ["7000000000000000001"], "success_conv_short_ids": [CONVERSATION]},
                 {"success_uids": [], "success_conv_short_ids": [int(CONVERSATION)]},
                 {"success_uids": [], "success_conv_short_ids": [OTHER_CONVERSATION]},
                 {"success_uids": [], "success_conv_short_ids": [CONVERSATION, CONVERSATION]},
                 {"success_uids": [], "success_conv_short_ids": [CONVERSATION, OTHER_CONVERSATION]},
                 {"success_uids": None, "success_conv_short_ids": [CONVERSATION]},
                 {"status_code": False, "success_uids": [], "success_conv_short_ids": [CONVERSATION]},
                 {"status_info": {"code": "0"}, "success_uids": [], "success_conv_short_ids": [CONVERSATION]}]
        cases.extend({"status_info": malformed, "success_uids": [],
                      "success_conv_short_ids": [CONVERSATION]}
                     for malformed in (None, [], "unconfirmed", False))
        for body in cases:
            with self.subTest(body=body):
                out = self.send(body)
                self.assertFalse(out["accepted"])
                self.assertTrue(out["ambiguous"])
                self.assertEqual(len(self.seen), 1)

    def test_explicit_business_errors_reject_without_retry_or_private_echo(self):
        base = {"success_uids": [], "success_conv_short_ids": [CONVERSATION]}
        for body in ({**base, "status_code": 8}, {**base, "error_code": 9},
                     {**base, "status_info": {"code": 10}}):
            with self.subTest(body=body):
                out = self.send(body)
                self.assertFalse(out["accepted"])
                self.assertFalse(out["ambiguous"])
                self.assertEqual(len(self.seen), 1)
                self.assertNotIn(CONVERSATION, str(out))

    def test_redirect_http_error_html_and_invalid_root_are_ambiguous_and_not_retried(self):
        for status in (301, 302, 307, 400, 500):
            with self.subTest(status=status):
                out = self.send(status=status, headers={"Location": "https://example.invalid/redirect"})
                self.assertFalse(out["accepted"])
                self.assertTrue(out["ambiguous"])
                self.assertEqual(len(self.seen), 1)
        for body in ([], None, "html", True):
            if body is None:
                continue
            with self.subTest(body=body):
                out = self.send(body)
                self.assertFalse(out["accepted"])
                self.assertTrue(out["ambiguous"])
                self.assertEqual(len(self.seen), 1)

    def test_timeout_is_ambiguous_and_never_retried(self):
        calls = []
        def handler(request):
            calls.append(request)
            raise httpx.ReadTimeout(TOKEN + SECRET, request=request)
        out = share.submit_share(conversation_id=CONVERSATION, card=card(), service=service(),
                                 transport=httpx.MockTransport(handler))
        self.assertEqual(len(calls), 1)
        self.assertFalse(out["accepted"])
        self.assertTrue(out["ambiguous"])
        self.assertNotIn(TOKEN, str(out))
        self.assertNotIn(SECRET, str(out))

    def test_html_and_oversized_bodies_are_not_adopted_by_any_adapter(self):
        for content in (b"<html>login required</html>", b"x" * 1_048_577):
            with self.subTest(size=len(content)):
                calls = []
                def handler(request):
                    calls.append(request)
                    return httpx.Response(200, content=content)
                transport = httpx.MockTransport(handler)
                recipients = share.fetch_recipients(service(), transport)
                media = share.fetch_share_track(track_id=TRACK, artist_id=ARTIST,
                                                service=service(), transport=transport)
                sent = share.submit_share(conversation_id=CONVERSATION, card=card(),
                                          service=service(), transport=transport)
                self.assertFalse(recipients["available"])
                self.assertFalse(media["available"])
                self.assertFalse(sent["accepted"])
                self.assertTrue(sent["ambiguous"])
                self.assertEqual(len(calls), 3)

    def test_validation_is_offline_exact_and_never_mutates_the_card(self):
        expected = card()
        self.assertIsNone(share.validate_share(CONVERSATION, expected))
        self.assertEqual(expected, card())
        invalid = [None, {}, {**card(), "extra": "ignored"}, {**card(), "aweType": "8700"},
                   {**card(), "music_id": int(TRACK)}, {**card(), "music_name": ""},
                   {**card(), "music_author_name": "另一个名字"},
                   {**card(), "music_name": "\ud800", "music_author_name": "\ud800"}]
        for change in ({"width": False}, {"height": 0.0}, {"url_list": []},
                       {"url_list": ["https://example.invalid/cover"]}):
            invalid.append({**card(), "music_cover": {**card()["music_cover"], **change}})
        for music in invalid:
            with self.subTest(music=repr(music)[:100]), self.assertRaises(ValueError):
                share.validate_share(CONVERSATION, music)
        for selected in (None, 1, True, "0", "01", "１", "9" * 33, []):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                share.validate_share(selected, card())

    def test_unbound_task_host_invalid_input_or_credentials_never_send(self):
        calls = []
        def handler(request):
            calls.append(request)
            raise AssertionError("must not request")
        transport = httpx.MockTransport(handler)
        for bad_service in (None, {}, {**service(), "host": TASK_HOST}, {**service(), "host": "evil.invalid"}):
            self.assertFalse(share.fetch_recipients(bad_service, transport)["available"])
            self.assertFalse(share.fetch_share_track(track_id=TRACK, artist_id=ARTIST,
                service=bad_service, transport=transport)["available"])
            self.assertFalse(share.submit_share(conversation_id=CONVERSATION, card=card(),
                service=bad_service, transport=transport)["accepted"])
        self.assertFalse(share.submit_share(conversation_id="0", card=card(),
            service=service(), transport=transport)["accepted"])
        self.assertFalse(share.submit_share(conversation_id=CONVERSATION,
            card={**card(), "music_name": TOKEN, "music_author_name": TOKEN},
            service=service(), transport=transport)["accepted"])
        self.assertFalse(share.fetch_share_track(track_id="0", artist_id=ARTIST,
            service=service(), transport=transport)["available"])
        numeric_service = {**service(), "headers": {"x-tt-token": CONVERSATION}}
        self.assertFalse(share.submit_share(conversation_id=CONVERSATION, card=card(),
            service=numeric_service, transport=transport)["accepted"])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
