"""福利执行结果的离屏回归；结构化已确认动作与待办必须同时可见。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class NoRequestApi:
    def get(self, *_args, **_kwargs):
        raise AssertionError("result rendering must not send requests")

    post = get


class WelfarePartialResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from app import task_switches
        from app.desktop.welfare_page import WelfarePage

        tmp = tempfile.TemporaryDirectory(prefix="welfare_result_ui_")
        self.addCleanup(tmp.cleanup)
        for guard in (
            patch.object(task_switches, "SWITCHES_PATH", Path(tmp.name) / "switches.json"),
            patch("requests.sessions.Session.request", side_effect=AssertionError("external HTTP forbidden")),
            patch("webbrowser.open", side_effect=AssertionError("browser control forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("external process forbidden")),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        self.page = WelfarePage(NoRequestApi())
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.close)

    def test_confirmed_action_and_pending_render_as_partial_with_both_details(self):
        # 模拟执行器已独立回读任务状态和余额的结果，而非仅有接口成功响应。
        cached = {
            "ok": False, "summary": "已确认 1 项，待办 2 项",
            "accounts": [{
                "name": "测试账号", "ok": False, "partial": True,
                "actions": [{"name": "每日签到", "state": "confirmed", "reported_coin": 5}],
                "pending": [
                    {"name": "广告奖励", "reason": "缺少真实广告播放与完成凭据"},
                    {"name": "在线奖励", "reason": "尚未到领取时间"},
                ],
                "before": {"coin": 20}, "wallet": {"coin": 25},
                "coin_change": 5, "reward_verified": True,
            }],
        }
        self.page._render_cached(cached)
        top = self.page.state_tree.topLevelItem(0)
        self.assertEqual(top.text(0), "测试账号")
        self.assertTrue(top.text(1).startswith("部分完成："))
        self.assertIn("广告奖励：缺少真实广告播放与完成凭据", top.text(1))
        self.assertIn("在线奖励：尚未到领取时间", top.text(1))
        self.assertEqual(top.toolTip(1), top.text(1))
        details = {top.child(i).text(0): top.child(i).text(1) for i in range(top.childCount())}
        self.assertIn("每日签到", details["操作核验"])
        self.assertIn("confirmed", details["操作核验"])
        self.assertIn("尚未到领取时间", details["未完成项"])
        self.assertEqual(details["金币净变化"], "5")
        self.assertEqual(details["新增奖励已核实"], "是")
        self.assertNotIn("partial", details)

    def test_partial_without_pending_reason_uses_error_details(self):
        self.page._render_cached({"accounts": [{
            "name": "测试账号", "ok": False, "partial": True,
            "errors": ["后续资产查询失败"],
        }]})
        self.assertEqual(self.page.state_tree.topLevelItem(0).text(1), "部分完成：后续资产查询失败")

    def test_read_only_balance_is_separate_from_identity_tasks_and_rewards(self):
        for verified, expected in (
            (False, "余额已读取；身份未核实；任务未接入"),
            (True, "余额与身份已核实；任务未接入"),
        ):
            with self.subTest(identity_verified=verified):
                self.page._render_cached({"accounts": [{
                    "name": "快手活动账号", "ok": False, "query_ok": True,
                    "read_only": True, "identity_verified": verified,
                    "balance_observed": True, "tasks_completed": 0,
                    "reward_verified": False, "wallet": {"coin": 50, "cash": "0.25"},
                }]})
                item = self.page.state_tree.topLevelItem(0)
                self.assertEqual(item.text(1), expected)
                details = {item.child(i).text(0): item.child(i).text(1)
                           for i in range(item.childCount())}
                self.assertEqual(details["新增奖励已核实"], "否")
                self.assertEqual(details["已确认完成任务数"], "0")

    def test_ordinary_success_and_failure_keep_existing_status(self):
        self.page._render_cached({"accounts": [
            {"name": "已完成", "ok": True, "points": 50},
            {"name": "未完成", "ok": False, "error": "登录态已过期"},
        ]})
        self.assertEqual(self.page.state_tree.topLevelItem(0).text(1), "成功")
        self.assertEqual(self.page.state_tree.topLevelItem(1).text(1), "失败：登录态已过期")
        self.assertEqual(self.page.state_tree.topLevelItem(0).childCount(), 1)


if __name__ == "__main__":
    unittest.main()
