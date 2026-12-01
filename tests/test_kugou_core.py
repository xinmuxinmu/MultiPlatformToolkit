"""酷狗任务顺序与游戏勋章任务回归测试。"""
from pathlib import Path
import sys
import unittest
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
            "userid": "123", "token": "token", "mid": "mid",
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
            "userid": "123", "token": "token", "mid": "mid",
        })
        with patch.object(client, "_request", return_value={"status": 1}) as request:
            client.signon("20261201")

        request.assert_called_once()
        args, kwargs = request.call_args
        self.assertEqual(args[0], client.SIGN_PATH)
        self.assertEqual(kwargs["method"], "POST")
        self.assertEqual(kwargs["body"], {"code": "20261201", "source": "-"})
        self.assertEqual(kwargs["params"]["signature"],
                         core.sign_web({k: v for k, v in kwargs["params"].items()
                                        if k != "signature"}))

    def test_concept_risk_check_uses_daily_sign_task_id(self):
        client = core.ConceptSignClient({
            "userid": "123", "token": "token", "mid": "mid",
        })
        with patch.object(client, "_request", return_value={"status": 1}) as request:
            client.check_risk()

        self.assertEqual(request.call_args.args[0], client.RISK_PATH)
        self.assertEqual(request.call_args.kwargs["params"]["taskid"], 100001)

    def test_concept_sign_already_signed_does_not_check_risk_or_submit(self):
        client = core.ConceptSignClient({
            "userid": "123", "token": "token", "mid": "mid",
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
            "userid": "123", "token": "token", "mid": "mid",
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
            "userid": "123", "token": "token", "mid": "mid",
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
