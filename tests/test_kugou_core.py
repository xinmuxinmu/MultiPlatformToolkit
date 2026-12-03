"""酷狗任务顺序与游戏勋章任务回归测试。"""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.kugou import core


def _medal_info(tasks):
    return {
        "today": 0,
        "tasks": tasks,
        "task_done": 0,
        "task_total": len(tasks),
    }


class KugouCoreTests(unittest.TestCase):
    def test_concept_sign_state_selects_today_and_signed_flag(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123", "concept_sign_token": "token", "mid": "mid",
        })
        with patch.object(client, "_request", return_value={
            "status": 1, "errcode": 0,
            "data": {"list": [
                {"today": 0, "state": 2, "code": "old"},
                {"today": 1, "state": 1, "code": "today", "award_coins": 120},
            ]},
        }) as request:
            state = client.sign_state()

        self.assertTrue(state["signed"])
        self.assertEqual(state["today"]["code"], "today")
        self.assertEqual(request.call_args.args[0], client.STATE_PATH)
        params = request.call_args.kwargs["params"]
        self.assertEqual(params["appid"], 3114)
        self.assertEqual(params["srcappid"], core.SRCAPPID)
        self.assertEqual(params["uuid"], "mid")
        self.assertGreater(params["clienttime"], 1_000_000_000_000)

    def test_concept_signon_uses_daily_code_and_source_in_json_body(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123", "concept_sign_token": "token", "mid": "mid",
        })
        with patch.object(client, "_request", return_value={"status": 1}) as request:
            client.signon("20261201")

        request.assert_called_once()
        args, kwargs = request.call_args
        self.assertEqual(args[0], client.SIGN_PATH)
        self.assertEqual(kwargs["method"], "POST")
        self.assertEqual(kwargs["body"], {"code": "20261201", "source": "-"})
        signed_body = json.dumps(
            kwargs["body"], separators=(",", ":"), ensure_ascii=False)
        unsigned_params = {k: v for k, v in kwargs["params"].items()
                           if k != "signature"}
        self.assertEqual(kwargs["params"]["signature"],
                         core.sign_web(unsigned_params, signed_body))
        self.assertNotEqual(kwargs["params"]["signature"],
                            core.sign_web(unsigned_params))

    def test_concept_state_request_uses_mobile_auth_headers_without_raw_cookie(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123456789", "concept_sign_token": "raw-test-token", "mid": "test-mid",
        })
        self.assertEqual(client.token, "raw-test-token")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"status":1,"data":{"list":[{"today":1,"state":0,"code":"today"}]}}'

        with patch("modules.kugou.core.urllib.request.urlopen",
                   side_effect=[Response(), Response()]) as opened:
            client.sign_state()
            client.sign_state()

        requests = [call.args[0] for call in opened.call_args_list]
        self.assertEqual(parse_qs(urlsplit(requests[0].full_url).query)["token"],
                         ["raw-test-token"])
        headers = [{key.lower(): value for key, value in req.header_items()}
                   for req in requests]
        self.assertEqual(headers[0]["kg-fake"], "123456789")
        self.assertRegex(headers[0]["kg-rf"], r"^[0-9a-f]{8}$")
        self.assertNotEqual(headers[0]["kg-rf"], headers[1]["kg-rf"])
        self.assertRegex(headers[0]["kg-thash"], r"^[0-9a-f]{16}$")
        self.assertEqual(headers[0]["kg-thash"], headers[1]["kg-thash"])
        self.assertEqual(headers[0]["accept"], "*/*")
        self.assertEqual(headers[0]["accept-language"], "zh-Hans-CN;q=1, en-CN;q=0.9")
        self.assertIn("uni-useragent", headers[0])
        self.assertNotIn("cookie", headers[0])
        self.assertNotIn("raw-test-token", str(headers))

    def test_concept_state_error_includes_server_code(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123", "concept_sign_token": "token", "mid": "mid",
        })
        with patch.object(client, "_request", return_value={
            "status": 0, "errcode": 20018, "error": "请先登录",
        }):
            with self.assertRaisesRegex(core.KugouError, "errcode=20018"):
                client.sign_state()

    def test_concept_sign_requires_its_own_login_instead_of_app_token(self):
        with self.assertRaisesRegex(core.KugouError, "签到专用登录态"):
            core.ConceptSignClient({
                "userid": "123", "token": "standard-app-token",
            })

    def test_existing_concept_login_gets_a_stable_thash_on_load(self):
        from modules.account_center import cookies as cookie_accounts

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            config_path = home / "config.json"
            config_path.write_text(
                '{"token":"standard-token","concept_sign_token":'
                '"concept-token","concept_sign_userid":"456"}',
                encoding="utf-8")
            with (
                patch.object(core, "HOME", home),
                patch.object(core, "CONFIG_PATH", config_path),
                # The account store lives outside HOME; isolate it so a real
                # local account cannot overwrite the temp config under test.
                patch.object(cookie_accounts, "STORE_PATH",
                             home / "accounts.json"),
            ):
                first = core.load_config()
                second = core.load_config()

        self.assertRegex(first["concept_sign_thash"], r"^[0-9A-F]{16}$")
        self.assertEqual(first["concept_sign_thash"], second["concept_sign_thash"])
        self.assertEqual(second["token"], "standard-token")

    def test_concept_sign_qr_uses_legacy_app_identity_and_saves_separately(self):
        self.assertEqual(core._platform_ids("concept_sign"), (3114, 11594))
        self.assertEqual(core._platform_ids("lite"), (3116, 11440))
        cfg = {
            "mid": "device-mid", "token": "standard-app-token",
            "userid": "123", "cookie": "standard-cookie",
        }
        with (
            patch.object(core, "load_config", return_value=cfg),
            patch.object(core, "save_config") as save,
            patch.object(core, "_login_get", return_value={
                "data": {"qrcode": "qr-key", "qrcode_img": "image"},
            }) as login_get,
            patch.object(core.ConceptSignClient, "sign_state", return_value={
                "signed": False, "today": {"state": 0},
            }) as verify,
        ):
            qr = core.qr_start("concept_sign")
            self.assertEqual(qr["key"], "qr-key")
            start_params = login_get.call_args.args[1]
            self.assertEqual(start_params["appid"], 1001)
            self.assertIn("appid=3114", start_params["qrcode_txt"])

            login_get.return_value = {"data": {
                "status": 4, "token": "concept-only-token", "userid": "456",
            }}
            result = core.qr_poll("qr-key", "concept_sign")
            self.assertEqual(login_get.call_args.args[1]["appid"], 3114)
            self.assertEqual(login_get.call_args.args[1]["clientver"], 11594)

        self.assertEqual(result["stage"], "success")
        self.assertEqual(cfg["concept_sign_token"], "concept-only-token")
        self.assertEqual(cfg["concept_sign_userid"], "456")
        self.assertRegex(cfg["concept_sign_thash"], r"^[0-9A-F]{16}$")
        self.assertEqual(cfg["token"], "standard-app-token")
        self.assertEqual(cfg["userid"], "123")
        self.assertEqual(cfg["cookie"], "standard-cookie")
        self.assertIn("接口验证通过", result["msg"])
        verify.assert_called_once()
        save.assert_called_once_with(cfg)

    def test_concept_sign_qr_does_not_claim_login_when_auth_probe_fails(self):
        cfg = {"mid": "device-mid", "token": "standard-token",
               "userid": "123", "cookie": "standard-cookie"}
        with (
            patch.object(core, "load_config", return_value=cfg),
            patch.object(core, "save_config"),
            patch.object(core, "_login_get", return_value={"data": {
                "status": 4, "token": "concept-token", "userid": "456",
            }}),
            patch.object(core.ConceptSignClient, "sign_state",
                         side_effect=core.KugouError(
                             "读取概念版签到状态失败：请先登录 (errcode=11002)", 11002)),
        ):
            result = core.qr_poll("qr-key", "concept_sign")

        self.assertEqual(result["stage"], "stored_unverified")
        self.assertIn("签到接口验证失败", result["msg"])
        self.assertIn("errcode=11002", result["msg"])
        self.assertEqual(cfg["concept_sign_token"], "concept-token")

    def test_medal_auth_error_explains_app_identity_mismatch(self):
        client = core.MedalClient("123", "test-token", mid="mid")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"errcode":20017}'

        with (
            patch("modules.kugou.core.urllib.request.urlopen",
                  return_value=Response()),
            self.assertRaisesRegex(core.KugouError, "与标准版接口不匹配或已失效"),
        ):
            client.progress_list("188254")

    def test_activity_scratch_list_uses_captured_app_identity_and_signed_body(self):
        client = core.KugouActivityClient("123", "test-token", mid="test-mid", dfid="test-dfid")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"errcode":0,"status":1,"data":{"chance_num":2,"task_list":[]}}'

        with patch("modules.kugou.core.urllib.request.urlopen", return_value=Response()) as opened:
            result = client.scratch_task_list(188254)

        request = opened.call_args.args[0]
        parsed = urlsplit(request.full_url)
        params = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        signature = params.pop("signature")
        self.assertEqual(parsed.netloc, "gateway.kugou.com")
        self.assertEqual(parsed.path, "/singerdiscussgo/v1/scratch_card/task_list")
        self.assertEqual(params["appid"], "1000")
        self.assertEqual(params["clientver"], "20929")
        body = json.loads(request.data)
        self.assertEqual(body, {"singer_id": 188254, "activity_id": 1})
        self.assertEqual(signature, core.sign_web(params, json.dumps(body, separators=(",", ":"))))
        self.assertEqual(request.get_header("Accept"), "*/*")
        self.assertEqual(request.get_header("Accept-language"), "zh-Hans-CN;q=1, en-CN;q=0.9")
        self.assertTrue(request.get_header("User-agent").startswith("IPhone-20929-KGTuiBiWeb#"))
        self.assertEqual(request.get_header("Kg-fake"), "123")
        self.assertEqual(request.get_header("Kg-fake-type"), "0,2")
        self.assertEqual(request.get_header("Kg-fake-subtype"), "0,0,0")
        self.assertEqual(len(request.get_header("Kg-rf")), 32)
        self.assertEqual(request.get_header("Kg-rfb"), "0")
        self.assertEqual(result["data"]["chance_num"], 2)

    def test_activity_task_parsers_keep_only_safe_progress_fields(self):
        scratch = core._activity_data({"errcode": 0, "status": 1, "data": {
            "chance_num": 1,
            "task_list": [{"task_id": "fans_task_finish", "name": "领取", "times": 5,
                           "finish_times": 9, "task_status": 2,
                           "sec_tasks": [{"task_id": "play", "times": 3,
                                          "finish_times": 3, "task_status": 1,
                                          "auth_sign": "must-not-leak"}]}],
        }}, "刮刮乐")
        rows = core._activity_task_rows(scratch["task_list"])
        self.assertEqual(rows[0]["finish"], 9)
        self.assertEqual(rows[0]["need"], 5)
        self.assertEqual(rows[0]["task_status"], 2)
        self.assertNotIn("auth_sign", str(rows))

        welfare = core._activity_data({"errcode": 0, "status": 1, "data": {
            "list": {"task_id": "ad_mystery:ad_mystery:50", "name": "浏览广告",
                     "times": 4, "finish_times": 1},
        }}, "福利盲盒")
        self.assertEqual(core._activity_task_rows(welfare["list"])[0]["finish"], 1)

    def test_scratch_award_array_is_logged_from_captured_response_shape(self):
        messages = []

        class ActivityClient:
            def scratch_off(self, _singer_id):
                return {"errcode": 0, "status": 1, "data": [
                    {"award_name": "守护值", "award_num": 20},
                ]}

        daily = core.KugouDaily({}, lambda _level, message: messages.append(message))
        with patch.object(daily, "_read_scratch_card", return_value={"chance_num": 0, "tasks": []}):
            result, completed = daily._run_scratch_card(
                ActivityClient(), 188254, {"chance_num": 1, "tasks": []})

        self.assertEqual(completed, 1)
        self.assertEqual(result["chance_num"], 0)
        self.assertTrue(any("获得守护值 +20" in message for message in messages))

    def test_activity_read_failures_keep_cached_state_and_add_error(self):
        previous = {"activities": {
            "scratch_card": {"chance_num": 2, "tasks": [{"name": "旧刮奖进度"}]},
            "welfare_box": {"tasks": [{"name": "旧盲盒进度"}]},
        }}
        daily = core.KugouDaily({"medal_singer_id": "188254"}, lambda *_: None)
        with (
            patch("modules.kugou.core.load_state", return_value=previous),
            patch.object(daily, "_read_scratch_card", side_effect=core.KugouError("刮奖读取失败")),
            patch.object(daily, "_read_welfare_box", return_value={"tasks": [{"name": "新盲盒进度"}]}),
        ):
            result = daily._fetch_activities(object())

        self.assertEqual(result["scratch_card"]["chance_num"], 2)
        self.assertEqual(result["scratch_card"]["tasks"][0]["name"], "旧刮奖进度")
        self.assertEqual(result["scratch_card"]["error"], "刮奖读取失败")
        self.assertNotIn("error", result["welfare_box"])
        self.assertEqual(result["welfare_box"]["tasks"][0]["name"], "新盲盒进度")

    def test_activity_client_failure_preserves_cache_with_errors(self):
        previous = {"activities": {
            "scratch_card": {"chance_num": 3},
            "welfare_box": {"tasks": [{"finish": 1}]},
        }}
        daily = core.KugouDaily({}, lambda *_: None)
        with patch("modules.kugou.core.load_state", return_value=previous):
            result = daily._fetch_activities(client_error=core.KugouError("客户端无效"))

        self.assertEqual(result["scratch_card"]["chance_num"], 3)
        self.assertEqual(result["welfare_box"]["tasks"][0]["finish"], 1)
        self.assertEqual(result["scratch_card"]["error"], "客户端无效")
        self.assertEqual(result["welfare_box"]["error"], "客户端无效")

    def test_scratch_card_claims_server_ready_task_then_draws_once(self):
        events = []

        class ActivityClient:
            def claim_scratch_chance(self, singer_id):
                events.append(("claim", singer_id))
                return {"errcode": 0, "status": 1, "data": {}}

            def scratch_off(self, singer_id):
                events.append(("scratch", singer_id))
                return {"errcode": 0, "status": 1,
                        "data": {"award_name": "守护值", "award_type": "fans_guard"}}

        daily = core.KugouDaily({}, lambda *_: None)
        current = {"chance_num": 0, "tasks": [{
            "task_id": "fans_task_finish", "finish": 9, "need": 5,
            "task_status": 2,
        }]}
        after_claim = {"chance_num": 1, "tasks": [{
            "task_id": "fans_task_finish", "finish": 9, "need": 5,
            "task_status": 1,
        }]}
        after_draw = {"chance_num": 0, "tasks": after_claim["tasks"]}
        with patch.object(daily, "_read_scratch_card", side_effect=[after_claim, after_draw]) as read:
            result, completed = daily._run_scratch_card(ActivityClient(), 188254, current)

        self.assertEqual(events, [("claim", 188254), ("scratch", 188254)])
        self.assertEqual(completed, 2)
        self.assertEqual(result["chance_num"], 0)
        self.assertEqual(read.call_count, 2)

    def test_scratch_card_does_not_claim_unready_task_or_draw_without_ticket(self):
        class ActivityClient:
            def claim_scratch_chance(self, *_args):
                raise AssertionError("not ready")

            def scratch_off(self, *_args):
                raise AssertionError("no available ticket")

        daily = core.KugouDaily({}, lambda *_: None)
        state = {"chance_num": 0, "tasks": [{
            "task_id": "fans_task_finish", "finish": 4, "need": 5,
            "task_status": 0,
        }]}
        with patch.object(daily, "_read_scratch_card", side_effect=AssertionError("no reread")):
            result, completed = daily._run_scratch_card(ActivityClient(), 188254, state)
        self.assertEqual(completed, 0)
        self.assertEqual(result["chance_num"], 0)

    def test_scratch_card_consumes_at_most_one_existing_ticket(self):
        events = []

        class ActivityClient:
            def claim_scratch_chance(self, *_args):
                raise AssertionError("task already claimed")

            def scratch_off(self, singer_id):
                events.append(singer_id)
                return {"errcode": 0, "status": 1, "data": {"award_name": "奖励"}}

        daily = core.KugouDaily({}, lambda *_: None)
        state = {"chance_num": 8, "tasks": [{
            "task_id": "fans_task_finish", "finish": 5, "need": 5,
            "task_status": 1,
        }]}
        after = {"chance_num": 7, "tasks": state["tasks"]}
        with patch.object(daily, "_read_scratch_card", return_value=after):
            result, completed = daily._run_scratch_card(ActivityClient(), 188254, state)
        self.assertEqual(events, [188254])
        self.assertEqual(completed, 1)
        self.assertEqual(result["chance_num"], 7)

    def test_all_free_task_automation_controls_scratch_card(self):
        class Client:
            def my_info(self):
                return {"data": {"userid": "123", "nickname": "Tester"}}

        class ActivityClient:
            pass

        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                daily = core.KugouDaily({
                    "auto_all_nonpaid": enabled,
                    "medal_enable": False,
                    "ad_enable": False,
                    "listen_enable": False,
                }, lambda *_: None)
                activity_state = {
                    "scratch_card": {"chance_num": 1, "tasks": []},
                    "welfare_box": {"tasks": []},
                }
                with (
                    patch.object(daily, "_client", return_value=Client()),
                    patch.object(daily, "_activity_client", return_value=ActivityClient()),
                    patch.object(daily, "_fetch_activities", return_value=activity_state),
                    patch.object(daily, "_run_scratch_card", return_value=(
                        {"chance_num": 0, "tasks": []}, 1)) as run_scratch,
                    patch.object(core, "load_state", return_value={}),
                    patch.object(core, "save_state"),
                ):
                    daily.run()

                if enabled:
                    run_scratch.assert_called_once()
                else:
                    run_scratch.assert_not_called()

    def test_concept_risk_check_uses_daily_sign_task_id(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123", "concept_sign_token": "token", "mid": "mid",
        })
        with patch.object(client, "_request", return_value={"status": 1}) as request:
            client.check_risk()

        self.assertEqual(request.call_args.args[0], client.RISK_PATH)
        self.assertEqual(request.call_args.kwargs["params"]["taskid"], 100001)

    def test_concept_sign_already_signed_does_not_check_risk_or_submit(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123", "concept_sign_token": "token", "mid": "mid",
        })
        with (
            patch.object(client, "sign_state", return_value={
                "signed": True, "today": {"code": "today"},
            }),
            patch.object(client, "check_risk") as risk,
            patch.object(client, "signon") as signon,
        ):
            result = core.KugouDaily({}, lambda *_: None)
            result._concept_client = lambda: client
            out = result.concept_sign()

        self.assertTrue(out["already"])
        risk.assert_not_called()
        signon.assert_not_called()

    def test_concept_sign_checks_risk_before_submitting_today_code(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123", "concept_sign_token": "token", "mid": "mid",
        })
        events = []
        with (
            patch.object(client, "sign_state", return_value={
                "signed": False, "today": {"code": "today", "award_coins": 120},
            }),
            patch.object(client, "check_risk", side_effect=lambda: events.append("risk")),
            patch.object(client, "signon", side_effect=lambda code: events.append(("sign", code)) or {"status": 1, "data": {"awards": {"coins": 120}}}),
        ):
            daily = core.KugouDaily({}, lambda *_: None)
            daily._concept_client = lambda: client
            out = daily.concept_sign()

        self.assertTrue(out["ok"])
        self.assertEqual(events, ["risk", ("sign", "today")])

    def test_concept_sign_risk_failure_never_submits(self):
        client = core.ConceptSignClient({
            "concept_sign_userid": "123", "concept_sign_token": "token", "mid": "mid",
        })
        with (
            patch.object(client, "sign_state", return_value={
                "signed": False, "today": {"code": "today"},
            }),
            patch.object(client, "check_risk", side_effect=core.KugouError("需要风控验证")),
            patch.object(client, "signon") as signon,
        ):
            daily = core.KugouDaily({}, lambda *_: None)
            daily._concept_client = lambda: client
            with self.assertRaises(core.KugouError):
                daily.concept_sign()

        signon.assert_not_called()

    def test_game_medal_tasks_are_skipped_without_outside_finish(self):
        logs = []
        info = _medal_info([{
            "task_id": "play_game:FvxYRx",
            "name": "「上新」勋章皮肤配对挑战",
            "finish": 0,
            "need": 1,
        }])

        class MedalClient:
            def outside_finish(self, *args, **kwargs):
                raise AssertionError("游戏任务不应走通用外部上报")

        daily = core.KugouDaily(
            {"auto_all_nonpaid": True, "userid": "123"},
            lambda level, message: logs.append((level, message)),
        )
        with patch.object(daily, "_fetch_medal", side_effect=[info, info]):
            _, done, failed, skipped = daily._run_medal_tasks(MedalClient(), 188254)

        self.assertEqual((done, failed, skipped), (0, 0, 1))
        self.assertTrue(any("未接入自动闯关" in message for _, message in logs))

    def test_run_executes_medal_flow_before_vip_claims(self):
        events = []
        state = {
            "progress": {
                "date": core.today_str(),
                "listen": False,
                "ad": 0,
            }
        }

        class Client:
            def my_info(self):
                events.append("my_info")
                return {"data": {"nickname": "测试账号"}}

            def listen_song(self):
                events.append("listen")
                return {"status": 1}

            def ad_vip(self):
                events.append("ad")
                return {"status": 1}

        class MedalClient:
            def sign_in_additional(self, singer_id):
                events.append("medal")
                return {"errcode": 30001}

        cfg = {
            "userid": "123",
            "token": "token",
            "medal_enable": True,
            "medal_tasks_enable": False,
            "listen_enable": True,
            "ad_enable": True,
            "ad_times": 1,
        }
        daily = core.KugouDaily(cfg, lambda *_: None)
        medal_info = _medal_info([{
            "task_id": "sign_in",
            "name": "每日守护",
            "finish": 1,
            "need": 1,
        }])

        with (
            patch.object(daily, "_client", return_value=Client()),
            patch.object(daily, "_medal_client", return_value=MedalClient()),
            patch.object(daily, "_activity_client", return_value=object()),
            patch.object(daily, "_fetch_activities", return_value={
                "scratch_card": {"chance_num": 0, "tasks": []},
                "welfare_box": {"tasks": []},
            }),
            patch.object(daily, "_fetch_medal", return_value=medal_info),
            patch.object(daily, "_sleep"),
            patch.object(core, "load_state", return_value=state),
            patch.object(core, "save_state"),
            patch.object(core.time, "sleep"),
        ):
            result = daily.run()

        self.assertEqual(result["fail"], 0)
        self.assertLess(events.index("medal"), events.index("ad"))
        self.assertLess(events.index("ad"), events.index("listen"))
