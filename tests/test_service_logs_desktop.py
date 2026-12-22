"""Service task logs stay visible at the right and follow the newest line."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QTime, Qt
from PySide6.QtWidgets import QApplication

from app.desktop.log_view import RuntimeLog
from app.desktop.service_pages import SparkPage, StarskyPage, _ResultView


class ServiceLogDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def make_page(self, page_type):
        api = Mock()
        api.headers = {}
        page = page_type(api)
        self.addCleanup(page.deleteLater)
        return page

    def test_starsky_snapshot_keeps_source_order_and_removes_blank_lines(self):
        page = self.make_page(StarskyPage)
        page._status_loaded({"state": {}, "log_tail": ["oldest", "", "middle\n\n", "newest"]})
        self.assertIsInstance(page.result.summary, RuntimeLog)
        self.assertEqual(page.result.summary.toPlainText(), "oldest\nmiddle\nnewest")
        self.assertEqual(page.result.tabs.tabText(0), "运行日志")

    def test_starsky_log_is_right_of_tasks_and_visible_from_settings(self):
        page = self.make_page(StarskyPage)
        self.assertIs(page.content_splitter.widget(0), page.tabs)
        self.assertIs(page.content_splitter.widget(1), page.result)
        page.resize(880, 560)
        page.show()
        self.application.processEvents()
        self.assertGreater(page.result.x(), page.tabs.x())
        page.tabs.setCurrentIndex(1)
        self.application.processEvents()
        self.assertTrue(page.result.isVisible())
        self.assertTrue(page.account_combo.isVisible())
        page.close()

    def test_starsky_schedule_switch_reflects_state_and_saves_enable_or_disable(self):
        api = Mock()
        api.headers = {}
        page = StarskyPage(api)
        self.addCleanup(page.deleteLater)
        self.assertFalse(page.schedule_enabled.isChecked())
        self.assertIn("未启用", page.schedule_status.text())

        page._status_loaded({"state": {}, "task": {
            "exists": True, "enabled": False, "info": {"状态": "已禁用", "下次运行时间": "N/A"}}})
        self.assertFalse(page.schedule_enabled.isChecked())
        self.assertIn("已停用", page.schedule_status.text())

        page._status_loaded({"state": {}, "task": {
            "exists": True, "enabled": True, "info": {"状态": "就绪", "下次运行时间": "2026/12/23 9:30:00"}}})
        self.assertTrue(page.schedule_enabled.isChecked())
        self.assertIn("已启用", page.schedule_status.text())
        self.assertIn("2026/12/23 9:30:00", page.schedule_status.text())

        page.schedule_time.setTime(QTime(9, 45))
        page.schedule_enabled.setChecked(True)
        page.create_schedule()
        args, kwargs = api.post.call_args
        self.assertEqual(args[0], "/starsky/api/schedule")
        self.assertEqual(kwargs["body"], {"enabled": True, "time": "09:45"})

        page.schedule_enabled.setChecked(False)
        page.create_schedule()
        args, kwargs = api.post.call_args
        self.assertEqual(args[0], "/starsky/api/schedule")
        self.assertEqual(kwargs["body"], {"enabled": False})

    def test_starsky_initial_display_and_refresh_scroll_to_newest(self):
        page = self.make_page(StarskyPage)
        lines = [f"2026-12-03 09:{i // 60:02d}:{i % 60:02d} message {i}" for i in range(200)]
        page._status_loaded({"state": {}, "log_tail": lines})
        page.resize(880, 560)
        page.show()
        self.application.processEvents()
        scrollbar = page.result.summary.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        self.assertEqual(scrollbar.value(), scrollbar.maximum())
        scrollbar.setValue(0)
        page._status_loaded({"state": {}, "log_tail": lines + ["latest"]})
        self.application.processEvents()
        self.assertEqual(scrollbar.value(), scrollbar.maximum())
        self.assertTrue(page.result.summary.toPlainText().endswith("latest"))
        page.close()

    def test_spark_logs_remain_on_the_right_of_all_task_tabs(self):
        page = self.make_page(SparkPage)
        self.assertIs(page.content_splitter.widget(0), page.tabs)
        self.assertIs(page.content_splitter.widget(1), page.result)
        self.assertEqual([page.tabs.tabText(i) for i in range(page.tabs.count())],
                         ["定时任务", "添加任务", "好友"])
        page.resize(880, 560)
        page.show()
        for index in range(page.tabs.count()):
            page.tabs.setCurrentIndex(index)
            self.application.processEvents()
            self.assertTrue(page.result.isVisible())
        page.close()

    def test_spark_starting_batch_keeps_task_tab_and_selects_live_log(self):
        page = self.make_page(SparkPage)
        page.result.tabs.setCurrentIndex(1)
        page._batch_started({"data": {"running": True, "message": "started"}})
        self.assertEqual(page.tabs.currentIndex(), 0)
        self.assertIs(page.result.tabs.currentWidget(), page.result.summary)

    def test_spark_progress_lists_completed_results_in_original_order(self):
        view = _ResultView()
        self.addCleanup(view.deleteLater)
        view.show_data({"data": {"running": True, "total": 3, "done": 2, "ok": 1, "fail": 1,
                       "detail": [{"name": "first", "ok": True, "msg": "sent"},
                                  {"name": "second", "ok": False, "msg": "offline"}]}})
        text = view.summary.toPlainText()
        self.assertLess(text.index("first"), text.index("second"))
        self.assertNotIn("\n\n", text)
        self.assertIn("已完成 2 / 3", text)

    def test_spark_friend_search_filters_by_name_and_id_and_selects_visible(self):
        page = self.make_page(SparkPage)
        page._friends_loaded({"data": {"count": 3, "list": {
            "Number": ["a", "", "MS4wNUM"],
            "猜猜": ["b", "20", "MS4wGC"],
            "备份": ["c", "", "7549"],
        }}})
        self.assertEqual(page.friend_count.text(), "共 3 位好友")
        self.assertEqual(page.friends.visible_count(), 3)

        page.friend_search.setText("number")
        self.application.processEvents()
        self.assertEqual(page.friends.visible_count(), 1)
        self.assertEqual(page.friend_count.text(), "筛选到 1 / 共 3 位好友")
        self.assertFalse(page.friends.topLevelItem(0).isHidden())
        self.assertTrue(page.friends.topLevelItem(1).isHidden())

        page.friend_search.setText("ms4wgc")
        self.application.processEvents()
        self.assertEqual(page.friends.visible_count(), 1)
        self.assertFalse(page.friends.topLevelItem(1).isHidden())

        page.friend_search.setText("Number")
        self.application.processEvents()
        page.select_friends("all")
        self.assertEqual([row["name"] for row in page.friends.checked_rows()], ["Number"])

        page.friend_search.clear()
        self.application.processEvents()
        self.assertEqual(page.friends.visible_count(), 3)
        self.assertEqual(page.friend_count.text(), "共 3 位好友")
        self.assertEqual([row["name"] for row in page.friends.checked_rows()], ["Number"])

        self.assertEqual(page.friend.completer().filterMode(), Qt.MatchFlag.MatchContains)
        self.assertEqual(page.friend.completer().caseSensitivity(), Qt.CaseSensitivity.CaseInsensitive)
        page.close()


if __name__ == "__main__":
    unittest.main()
