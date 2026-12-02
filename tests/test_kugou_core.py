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
