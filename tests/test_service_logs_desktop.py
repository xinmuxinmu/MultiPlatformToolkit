"""Service task logs stay visible at the right and follow the newest line."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication

from app.desktop.log_view import RuntimeLog
from app.desktop.service_pages import OperationsPage, SparkPage, StarskyPage, _ResultView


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

    def test_operations_structured_response_remains_a_response_tree(self):
        page = self.make_page(OperationsPage)
        self.assertNotIsInstance(page.result, RuntimeLog)
        page.result.show_data({"message": "response", "items": [1, 2]})
        self.assertGreater(page.result.topLevelItemCount(), 0)


if __name__ == "__main__":
    unittest.main()
