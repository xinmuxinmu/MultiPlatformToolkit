"""Offline task-list normalization; no real credentials or account files."""
import json
from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans.fans_tasks import (BASE_URL, TASK_PATH, fetch_tasks,
                                          parse_task_payload)


LIVE = {"anchor_uid": "123456", "room_id": "", "fans_type": 1}
QISHUI = {"artist_id": "789012345", "anchor_uid": "123456", "room_id": 0}


def payload(items):
    return {"status_code": 0, "data": {"user_task": {"items": items}}}


class FansTasksTests(unittest.TestCase):
    def test_qishui_request_matches_captured_business_context_without_fans_type(self):
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=payload([]))
        out = fetch_tasks(QISHUI, app_context="qishui",
                          transport=httpx.MockTransport(handler))
        self.assertTrue(out["ok"])
        self.assertEqual(out["app_context"], "qishui")
        self.assertEqual(dict(seen[0].url.params), {
            "anchor_id": "123456", "anchor_open_id": "123456", "room_id": "0",
            "object_id": "789012345", "source": "12", "aid": "8478",
            "app_name": "luna", "device_platform": "iphone",
            "request_scene": "1", "biz_id": "1", "action": "1",
        })
        self.assertNotIn("fansclub_mode", seen[0].url.params)

    def test_common_params_allowlist_cannot_override_context_or_leak_credentials(self):
        seen = []
        public = {"channel": "appstore", "os_version": "18.2.1",
                  "version_name": "21.8.0", "device_type": "iPhone13,3",
                  "build_number": 100218010, "version_code": "100218010",
                  "language": "zh-Hans-CN", "ac": "5g"}
        supplied = {**public, "source": 15, "aid": 1128, "app_name": "aweme",
                    "device_platform": "android", "object_id": "999", "anchor_id": "999",
                    "anchor_open_id": "999", "room_id": "999", "action": 0,
                    "biz_id": 0, "request_scene": 0, "fansclub_mode": 1,
                    "device_id": "offline-query-secret", "sessionid": "offline-query-secret",
                    "token": "offline-query-secret", "unknown": "not-copied"}
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=payload([]))
        out = fetch_tasks(QISHUI, app_context="qishui", common_params=supplied,
                          transport=httpx.MockTransport(handler))
        params = dict(seen[0].url.params)
        self.assertEqual({key: params[key] for key in public},
                         {key: str(value) for key, value in public.items()})
        self.assertEqual(params["source"], "12")
        self.assertEqual(params["device_platform"], "iphone")
        self.assertEqual(params["object_id"], QISHUI["artist_id"])
        self.assertEqual(params["anchor_id"], QISHUI["anchor_uid"])
        self.assertEqual(params["room_id"], "0")
        self.assertNotIn("fansclub_mode", params)
        self.assertNotIn("offline-query-secret", str(seen[0].url))
        self.assertNotIn("not-copied", str(seen[0].url))
        self.assertNotIn("?", out["attempts"][0]["endpoint"])

    def test_invalid_common_param_values_are_not_serialized(self):
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=payload([]))
        for value in (True, None, [], {}, 1.5, "bad\r\nvalue", "v" * 101):
            with self.subTest(value=value):
                fetch_tasks(QISHUI, app_context="qishui", common_params={"channel": value},
                            transport=httpx.MockTransport(handler))
                self.assertNotIn("channel", seen[-1].url.params)

    def test_qishui_requires_own_artist_anchor_and_explicit_room(self):
        seen = []
        entries = [None, {}, LIVE, {**QISHUI, "artist_id": ""},
                   {**QISHUI, "artist_id": "https://example.com"},
                   {**QISHUI, "anchor_uid": "bad"}, {**QISHUI, "room_id": ""},
                   {**QISHUI, "room_id": None}, {**QISHUI, "room_id": False}]
        for entry in entries:
            with self.subTest(entry=entry):
                out = fetch_tasks(entry, app_context="qishui",
                                  transport=httpx.MockTransport(lambda request: seen.append(request)))
                self.assertFalse(out["ok"])
                self.assertEqual(out["attempts"], [])
        for context in ("luna", "", None, []):
            self.assertFalse(fetch_tasks(QISHUI, app_context=context,
                             transport=httpx.MockTransport(lambda request: seen.append(request)))["ok"])
        self.assertEqual(seen, [])

    def test_qishui_task_mapping_progress_reasons_and_safe_metadata(self):
        body = payload([
            {"task_type": 11003, "title": "听TA的歌20分钟", "description": "已获100亲密度",
             "completed_num": 650, "total_num": 1200, "status": 2},
            {"task_type": 11004, "title": "评论TA的歌曲4次", "completed_num": 3, "total_num": 4},
            {"task_type": 11005, "title": "分享TA的歌曲2次", "completed_num": 2, "total_num": 2},
        ])
        body["extra"] = {"now": 1795878435834, "logid": "not-copied"}
        body["data"]["user_info"] = {"intimacy": 56577, "increased_intimacy_today": 140,
                                        "level": 11, "next_level_intimacy": 68900,
                                        "uid": "not-copied", "nickname": "not-copied"}
        out = parse_task_payload(body, app_context="qishui")
        self.assertTrue(out["ok"])
        self.assertEqual(out["availability"], "available")
        self.assertEqual([item["id"] for item in out["tasks"]], ["listen", "comment", "share"])
        self.assertEqual([item["kind"] for item in out["tasks"]], ["playback", "manual", "manual"])
        self.assertEqual([item["progress"] for item in out["tasks"]], [
            {"completed_num": 650, "total_num": 1200},
            {"completed_num": 3, "total_num": 4}, {"completed_num": 2, "total_num": 2},
        ])
        self.assertIn("真实播放", out["tasks"][0]["reason"])
        self.assertNotIn("观看", out["tasks"][0]["reason"])
        self.assertIn("评论", out["tasks"][1]["reason"])
        self.assertIn("统计回执不等于已发送", out["tasks"][2]["reason"])
        self.assertEqual(out["observed_at"], "2026-11-28T23:07:15+08:00")
        self.assertEqual(out["observed_date"], "2026-11-28")
        self.assertEqual(out["observed_time_source"], "extra.now")
        self.assertEqual(out["user_info"], {"intimacy": 56577, "increased_intimacy_today": 140,
                                             "level": 11, "next_level_intimacy": 68900})
        self.assertNotIn("not-copied", json.dumps(out))

    def test_missing_tasks_and_explicit_empty_list_are_distinct(self):
        for body in ({"status_code": 0}, {"status_code": 0, "data": {}},
                     {"status_code": 0, "data": {"user_task": None}}):
            with self.subTest(body=body):
                out = parse_task_payload(body, app_context="qishui")
                self.assertFalse(out["ok"])
                self.assertEqual(out["tasks"], [])
                self.assertEqual(out["availability"], "missing")
        empty = parse_task_payload(payload([]), app_context="qishui")
        self.assertTrue(empty["ok"])
        self.assertEqual(empty["availability"], "available")
        self.assertEqual(empty["tasks"], [])

    def test_parser_rejects_malformed_tasks_and_only_keeps_nonnegative_numeric_summary(self):
        for body in ([], None, {"status_code": 0, "data": []},
                     {"status_code": 0, "data": {"user_task": []}},
                     {"status_code": 0, "data": {"user_task": {}}},
                     payload(["bad"]), payload([{}] * 201)):
            with self.subTest(body=str(body)[:60]):
                self.assertFalse(parse_task_payload(body)["ok"])
        body = payload([])
        body["data"]["user_info"] = {"intimacy": "56577", "increased_intimacy_today": -1,
                                        "level": True, "next_level_intimacy": 1.5}
        self.assertEqual(parse_task_payload(body)["user_info"], {"intimacy": 56577})
        body["status_code"] = 8
        self.assertEqual(parse_task_payload(body)["user_info"], {})

    def test_server_time_is_never_replaced_with_local_current_date(self):
        for extra in (None, {}, {"now": True}, {"now": -1}, {"now": "invalid"},
                      {"now": 99999999999999999999}):
            body = {**payload([]), "extra": extra}
            with self.subTest(extra=extra):
                out = parse_task_payload(body)
                self.assertIsNone(out["observed_at"])
                self.assertIsNone(out["observed_date"])
        body = {**payload([]), "extra": {"now": 1795878435}}
        self.assertEqual(parse_task_payload(body)["observed_date"], "2026-11-28")

    def test_http_date_fallback_and_payload_time_priority(self):
        for extra, expected, source in ((None, "2026-11-28T23:07:15+08:00", "http_date"),
                                       ({"now": 1795878435834}, "2026-11-28T23:07:15+08:00", "extra.now")):
            body = {**payload([]), "extra": extra}
            date = "Sat, 28 Nov 2026 15:07:15 GMT" if extra is None else "Sun, 29 Nov 2026 00:00:00 GMT"
            out = fetch_tasks(QISHUI, app_context="qishui", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=body, headers={"Date": date})))
            self.assertEqual(out["observed_at"], expected)
            self.assertEqual(out["observed_time_source"], source)
        for date in ("", "invalid"):
            out = fetch_tasks(LIVE, transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=payload([]), headers={"Date": date})))
            self.assertIsNone(out["observed_at"])
            self.assertIsNone(out["observed_date"])

    def test_http_and_offline_import_share_the_same_parser(self):
        body = {**payload([{"task_type": 11004, "title": "server offline-secret"}]),
                "extra": {"now": 1795878435834}}
        imported = parse_task_payload(body, secrets=("offline-secret",), app_context="qishui")
        requested = fetch_tasks(QISHUI, app_context="qishui", headers={"Cookie": "sessionid=offline-secret"},
                                transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))
        self.assertEqual({key: value for key, value in requested.items() if key != "attempts"}, imported)
        self.assertNotIn("offline-secret", json.dumps(imported))

    def test_qishui_response_target_mismatch_never_adopts_tasks(self):
        for mismatch in ({"extra": {"artist_id": "999999"}},
                         {"club_info": {"anchor_id": "999999"}},
                         {"club_info": {"anchor_open_id": "999999"}}):
            body = payload([{"task_type": 11003, "completed_num": 1200, "total_num": 1200}])
            body["data"].update(mismatch)
            with self.subTest(mismatch=mismatch):
                out = fetch_tasks(QISHUI, app_context="qishui", transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=body)))
                self.assertFalse(out["ok"])
                self.assertEqual(out["tasks"], [])
                self.assertIn("目标不符", out["message"])

    def test_qishui_empty_optional_open_id_keeps_exact_artist_and_anchor_tasks(self):
        for optional in ("", None):
            with self.subTest(optional=optional):
                body = payload([{"task_type": 11003, "completed_num": 0, "total_num": 1200}])
                body["data"].update(extra={"artist_id": QISHUI["artist_id"]},
                                    club_info={"anchor_id": QISHUI["anchor_uid"], "anchor_open_id": optional})
                out = fetch_tasks(QISHUI, app_context="qishui", transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=body)))
                self.assertTrue(out["ok"])
                self.assertEqual(out["tasks"][0]["api_task_type"], 11003)

    def test_qishui_token_and_cookie_headers_are_redacted_if_server_echoes_them(self):
        headers = {"x-tt-token-supplement": "offline-supplement-secret",
                   "x-tt-passport-mfa-token": "offline-mfa-secret",
                   "x-ss-cookie": "sessionid=offline-cookie-secret; sid_tt=offline-sid-secret",
                   "session-tlb-tag": "offline-session-tag-secret",
                   "bd-ticket-guard-client-cert": "offline-cert-secret"}
        title = " ".join(headers.values())
        body = payload([{"task_type": 11004, "title": title}])
        out = fetch_tasks(QISHUI, app_context="qishui", headers=headers,
                          transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))
        serialized = json.dumps(out)
        self.assertTrue(out["ok"])
        for secret in ("offline-supplement-secret", "offline-mfa-secret", "offline-cookie-secret",
                       "offline-sid-secret", "offline-session-tag-secret", "offline-cert-secret"):
            self.assertNotIn(secret, serialized)
        self.assertIn("已隐藏", out["tasks"][0]["title"])

    def test_exact_endpoint_params_cookie_and_actual_progress(self):
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=payload([
                {"task_type": 2, "title": "观看直播", "description": "观看20分钟", "status": 2,
                 "completed_num": 0, "total_num": 20, "button": {"content": ""}},
            ]))
        out = fetch_tasks(LIVE, headers={"Cookie": "sessionid=offline-session"}, transport=httpx.MockTransport(handler))
        self.assertTrue(out["ok"])
        request = seen[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(str(request.url.copy_with(query=None)), BASE_URL + TASK_PATH)
        self.assertEqual(dict(request.url.params), {
            "anchor_id": "123456", "anchor_open_id": "123456", "room_id": "",
            "source": "2", "fansclub_mode": "1", "aid": "1128", "device_platform": "android",
        })
        self.assertEqual(request.headers["Cookie"], "sessionid=offline-session")
        task = out["tasks"][0]
        self.assertEqual(task["id"], "live")
        self.assertEqual(task["progress"], {"completed_num": 0, "total_num": 20})
        self.assertEqual(task["status"], "进度 0 / 20")
        self.assertNotIn("已完成", task["status"])
        self.assertFalse(task["can_auto_checkin"])
        self.assertNotIn("offline-session", json.dumps(out))

    def test_paid_manual_and_checkin_types_never_execute(self):
        types = [1, 3, 9997, 11000, 11001, 11002, 12345]
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload([
            {"task_type": kind, "title": "官方任务", "description": "实际规则", "status": 2,
             "completed_num": 0, "total_num": 1, "button": {"content": "去处理", "schema": "aweme://private?token=not-returned"}}
            for kind in types
        ])))
        out = fetch_tasks(LIVE, transport=transport)
        self.assertEqual([task["id"] for task in out["tasks"]], ["light", "gift", "heat_checkin", "publish", "discussion", "invite", "http_task_12345"])
        self.assertEqual([task["kind"] for task in out["tasks"][:3]], ["paid", "paid", "checkin"])
        for task in out["tasks"]:
            self.assertEqual(task["source"], "official_http_snapshot")
            self.assertFalse(task["can_auto_checkin"])
            self.assertFalse(task["can_open"])
            self.assertEqual(task["manual_url"], "")
        self.assertEqual([task["can_open_entry"] for task in out["tasks"]],
                         [False, False, True, True, True, True, False])
        self.assertNotIn("not-returned", json.dumps(out))

    def test_status_two_is_not_completion_even_when_button_present(self):
        out = fetch_tasks(LIVE, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload([
            {"task_type": 11000, "title": "投稿", "status": 2, "completed_num": 0, "total_num": 1,
             "button": {"content": "去发布"}},
        ]))))
        self.assertEqual(out["tasks"][0]["status"], "进度 0 / 1 · 去发布")

    def test_empty_business_error_http_error_and_bad_schema_fail_closed(self):
        responses = [
            httpx.Response(200, content=b""),
            httpx.Response(200, json={"status_code": 8, "status_msg": "sessionid=offline-secret"}),
            httpx.Response(500, json=payload([])),
            httpx.Response(200, json={"status_code": 0, "data": {}}),
            httpx.Response(200, json=payload(["wrong-type"])),
            httpx.Response(200, text="<html>login</html>"),
            httpx.Response(200, json={"status_code": False, "data": {"user_task": {"items": []}}}),
        ]
        for response in responses:
            with self.subTest(status=response.status_code, body=response.content[:50]):
                out = fetch_tasks(LIVE, transport=httpx.MockTransport(lambda request, r=response: r))
                self.assertFalse(out["ok"])
                self.assertEqual(out["tasks"], [])
                self.assertNotIn("offline-secret", json.dumps(out))

    def test_observed_not_logged_in_error_has_fixed_message_and_adopts_no_progress(self):
        previous = parse_task_payload(payload([
            {"task_type": 11004, "completed_num": 1, "total_num": 4},
        ]), app_context="qishui")
        expected = "官方任务接口明确返回未登录，请重新登录任务会话后再读取；任务状态未知，不能视为进度清零。"
        for prompts in ("请登录后进入直播间", "offline-secret", None):
            body = {
                "status_code": 20003, "extra": {"now": 1795878435834},
                "data": {
                    "message": "User doesn't login", "prompts": prompts,
                    "user_info": {"intimacy": 0},
                    "user_task": {"items": [
                        {"task_type": 11004, "completed_num": 0, "total_num": 4},
                    ]},
                },
            }
            with self.subTest(prompts=prompts):
                out = parse_task_payload(body, app_context="qishui")
                self.assertFalse(out["ok"])
                self.assertEqual(out["availability"], "error")
                self.assertEqual(out["message"], expected)
                self.assertTrue(out["authentication_required"])
                self.assertEqual(out["tasks"], [])
                self.assertEqual(out["user_info"], {})
                self.assertIsNone(out["observed_at"])
                self.assertIsNone(out["observed_date"])
                serialized = json.dumps(out, ensure_ascii=False)
                for original in ("User doesn't login", "请登录后进入直播间", "offline-secret"):
                    self.assertNotIn(original, serialized)
        self.assertEqual(previous["tasks"][0]["progress"],
                         {"completed_num": 1, "total_num": 4})

    def test_unknown_20003_errors_do_not_infer_login_or_adopt_user_tasks(self):
        for data in (None, [], {}, {"prompts": "请登录后进入直播间"},
                     {"message": "User doesn't login "},
                     {"message": "user doesn't login"},
                     {"message": "other offline-secret"},
                     {"message": ["User doesn't login"]}):
            body = {"status_code": 20003, "data": data,
                    "status_msg": "User doesn't login"}
            if isinstance(data, dict):
                data["user_task"] = {"items": [
                    {"task_type": 11004, "completed_num": 4, "total_num": 4},
                ]}
            with self.subTest(data=data):
                out = parse_task_payload(body, app_context="qishui")
                self.assertFalse(out["ok"])
                self.assertEqual(out["availability"], "error")
                self.assertEqual(out["message"], "任务接口返回业务错误，未采用任务状态。")
                self.assertFalse(out["authentication_required"])
                self.assertEqual(out["tasks"], [])
                self.assertNotIn("offline-secret", json.dumps(out))

    def test_code_eight_login_message_is_unchanged(self):
        body = payload([{"task_type": 11004, "completed_num": 0, "total_num": 4}])
        body["status_code"] = 8
        out = parse_task_payload(body, app_context="qishui")
        self.assertFalse(out["ok"])
        self.assertEqual(out["availability"], "error")
        self.assertEqual(out["message"], "官方任务接口尚未确认登录。")
        self.assertFalse(out["authentication_required"])
        self.assertEqual(out["tasks"], [])

    def test_http_200_not_logged_in_error_keeps_business_code_and_fixed_message(self):
        body = {"status_code": 20003, "data": {
            "message": "User doesn't login", "prompts": "请登录后进入直播间",
            "user_task": {"items": [
                {"task_type": 11004, "completed_num": 0, "total_num": 4},
            ]},
        }}
        out = fetch_tasks(QISHUI, app_context="qishui", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=body)))
        self.assertFalse(out["ok"])
        self.assertEqual(out["tasks"], [])
        self.assertIn("明确返回未登录", out["message"])
        self.assertTrue(out["authentication_required"])
        self.assertEqual(out["attempts"][0]["http_status"], 200)
        self.assertEqual(out["attempts"][0]["business_code"], 20003)
        self.assertEqual(out["attempts"][0]["message"], out["message"])
        serialized = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("User doesn't login", serialized)
        self.assertNotIn("请登录后进入直播间", serialized)

    def test_redirect_is_not_followed_and_query_never_leaks(self):
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(302, headers={"Location": "https://example.com/?token=private"})
        out = fetch_tasks(LIVE, headers={"Cookie": "sessionid=offline-secret"}, transport=httpx.MockTransport(handler))
        self.assertFalse(out["ok"])
        self.assertEqual(len(seen), 1)
        self.assertEqual(out["attempts"][0]["body_kind"], "redirect")
        self.assertEqual(out["attempts"][0]["endpoint"], BASE_URL + TASK_PATH)
        self.assertNotIn("?", out["attempts"][0]["endpoint"])
        self.assertNotIn("offline-secret", json.dumps(out))
        self.assertNotIn("example.com", json.dumps(out))

    def test_network_error_does_not_echo_request_or_credentials(self):
        def handler(request):
            raise httpx.ReadTimeout("private: " + request.headers["Cookie"], request=request)
        out = fetch_tasks(LIVE, headers={"Cookie": "sessionid=offline-secret"}, transport=httpx.MockTransport(handler))
        self.assertFalse(out["ok"])
        self.assertIn("ReadTimeout", out["message"])
        self.assertNotIn("offline-secret", json.dumps(out))

    def test_invalid_anchor_room_or_missing_mode_does_not_request(self):
        seen = []
        transport = httpx.MockTransport(lambda request: seen.append(request))
        for entry in [None, {}, {"anchor_uid": "bad", "fans_type": 1},
                      {"anchor_uid": "123", "room_id": "https://example.com", "fans_type": 1},
                      {"anchor_uid": "123"}, {"anchor_uid": "123", "fans_type": True}]:
            self.assertFalse(fetch_tasks(entry, transport=transport)["ok"])
        self.assertEqual(seen, [])

    def test_empty_valid_list_is_success_and_duplicate_types_remain_distinct(self):
        out = fetch_tasks(LIVE, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload([]))))
        self.assertTrue(out["ok"])
        duplicate = fetch_tasks(LIVE, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload([
            {"task_type": 5, "title": "任务甲"}, {"task_type": 5, "title": "任务乙"},
        ]))))
        self.assertEqual([task["id"] for task in duplicate["tasks"]], ["http_task_5", "http_task_5_2"])

    def test_supplied_credentials_are_redacted_if_echoed_in_task_text(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload([
            {"task_type": 5, "title": "server offline-secret", "description": "sessionid=offline-secret"},
        ])))
        out = fetch_tasks(LIVE, headers={"Cookie": "sessionid=offline-secret"}, transport=transport)
        self.assertTrue(out["ok"])
        self.assertNotIn("offline-secret", json.dumps(out))
        self.assertIn("已隐藏", out["tasks"][0]["title"])


if __name__ == "__main__":
    unittest.main()
