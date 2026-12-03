"""Offline regression coverage for native pages' shared log behaviour."""
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QTabWidget

from app.desktop.amap_page import AmapPage
from app.desktop.chat_pages import DouyinPage, ExportPage
from app.desktop.log_view import RuntimeLog, chronological_entries, compact_log_text
from app.desktop.task_page import TaskPage


class NoNetworkApi:
    def get(self, *_args, **_kwargs):
        raise AssertionError("This test must not perform external operations.")

    post = get


class RuntimeLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widgets = []

    def keep(self, widget):
        self.widgets.append(widget)
        return widget

    def tearDown(self):
        for widget in self.widgets:
            widget.close()
            widget.deleteLater()
        self.app.processEvents()

    def assert_at_bottom(self, log):
        self.app.processEvents()
        bar = log.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())

    def test_snapshot_append_and_initial_show_are_compact_and_at_bottom(self):
        log = self.keep(RuntimeLog())
        log.resize(360, 160)
        log.setPlainText("\n" + "\n\n".join(f"记录 {index}" for index in range(100)) + "\n \n")
        log.show()
        self.assert_at_bottom(log)
        self.assertEqual(len(log.toPlainText().splitlines()), 100)
        log.verticalScrollBar().setValue(0)
        log.appendPlainText("\n最新内容\r\n\r\n  详细信息\n")
        self.assert_at_bottom(log)
        self.assertTrue(log.toPlainText().endswith("记录 99\n最新内容\n  详细信息"))
        self.assertTrue(log.isReadOnly())

    def test_unchanged_poll_keeps_document_and_updated_snapshot_follows_latest(self):
        log = self.keep(RuntimeLog())
        log.resize(360, 150)
        text = "\n".join(str(index) for index in range(100))
        log.setPlainText(text)
        log.show()
        self.app.processEvents()
        revision = log.document().revision()
        log.setPlainText(text + "\n\n")
        self.assertEqual(log.document().revision(), revision)
        log.setPlainText(text + "\n\n最新\n")
        self.assert_at_bottom(log)
        self.assertTrue(log.toPlainText().endswith("99\n最新"))

    def test_resize_and_reopening_default_to_latest_and_history_is_bounded(self):
        log = self.keep(RuntimeLog(max_blocks=120))
        log.resize(700, 500)
        log.setPlainText("\n".join(f"记录 {index}" for index in range(150)))
        log.show()
        self.assert_at_bottom(log)
        log.resize(300, 120)
        self.assert_at_bottom(log)
        log.hide()
        log.verticalScrollBar().setValue(0)
        log.show()
        self.assert_at_bottom(log)
        self.assertEqual(log.document().blockCount(), 120)
        self.assertEqual(log.toPlainText().splitlines()[0], "记录 30")

    def test_ordering_uses_sequence_then_dates_without_mutating_or_guessing(self):
        rows = [{"seq": 3}, {"seq": 1}, {"seq": 2}]
        self.assertEqual([row["seq"] for row in chronological_entries(rows)], [1, 2, 3])
        self.assertEqual(rows[0]["seq"], 3)
        dated = [{"time": "2026-12-03 09:30:00"}, {"time": "2026-12-02 09:30:00"}]
        self.assertEqual(chronological_entries(dated), dated[::-1])
        clock = [{"time": "11:01:03"}, {"time": "10:02:00"}]
        self.assertEqual(chronological_entries(clock), clock[::-1])
        unknown = [{"time": "now"}, {"message": "no metadata"}]
        self.assertEqual(chronological_entries(unknown), unknown)
        self.assertEqual(compact_log_text("\nfirst\r\n \r\n  detail\n"), "first\n  detail")

    def test_task_incremental_logs_are_ordered_deduplicated_and_survive_restart(self):
        page = self.keep(TaskPage(NoNetworkApi(), "/bili-vip", "B站大会员"))
        page.logs_loaded({"seq": 3, "logs": [
            {"id": 3, "text": "最后\n\n"},
            {"id": 1, "text": "最先"}, {"id": 2, "text": "中间"},
        ]})
        self.assertEqual(page.log.toPlainText(), "最先\n中间\n最后")
        page.logs_loaded({"seq": 4, "logs": [{"id": 3, "text": "最后"}, {"id": 4, "text": "新增"}]})
        self.assertEqual(page.log.toPlainText(), "最先\n中间\n最后\n新增")
        page.logs_loaded({"seq": 1, "logs": [{"id": 1, "text": "新一轮"}]})
        self.assertEqual(page.log.toPlainText(), "新一轮")
        self.assertEqual(page.seq, 1)
        self.assertEqual(page.overview_scroll.objectName(), "taskOverviewScroll")

    def test_task_poll_refetches_empty_restart_response_and_does_not_repeat_full_history(self):
        full = {"seq": 5, "logs": [{"id": i, "text": f"新记录 {i}"} for i in range(1, 6)]}
        empty = {"seq": 5, "logs": []}
        for empty_on_restart in (True, False):
            with self.subTest(empty_on_restart=empty_on_restart):
                class PollingApi:
                    def __init__(self):
                        self.cursors = []
                        self.responses = [empty, full, empty] if empty_on_restart else [full, empty]

                    def get(self, path, callback, *, params, done, **_kwargs):
                        self.cursors.append(params["since"])
                        callback(self.responses.pop(0))
                        done()

                api = PollingApi()
                page = self.keep(TaskPage(api, "/bili-vip", "B站"))
                page.seq = 100
                page.log.setPlainText("重启前的日志")
                page.poll()
                if empty_on_restart:
                    self.assertEqual(page.seq, 0)
                    page.poll()
                self.assertEqual(page.seq, 5)
                page.poll()
                self.assertEqual(api.cursors, [100, 0, 5] if empty_on_restart else [100, 5])
                self.assertEqual(page.log.toPlainText(), "\n".join(f"新记录 {i}" for i in range(1, 6)))

    def test_task_logs_stay_visible_outside_the_left_scroll_area_in_small_windows(self):
        for prefix in ("/qq", "/netease-fans", "/kugou", "/bili-vip", "/heybox", "/signin", "/ai-checkin"):
            with self.subTest(platform=prefix):
                page = self.keep(TaskPage(NoNetworkApi(), prefix, prefix))
                page.resize(650, 330)
                page.log.setPlainText("\n".join(f"任务 {i}" for i in range(100)))
                page.show()
                self.app.processEvents()
                self.app.processEvents()
                self.assertTrue(page._compact_overview)
                self.assertTrue(page.overview_scroll.isAncestorOf(page.account_card))
                self.assertFalse(page.overview_scroll.isAncestorOf(page.log))
                bottom = page.log.mapTo(page, QPoint(page.log.width() - 1, page.log.height() - 1))
                self.assertTrue(page.rect().contains(bottom))
                self.assert_at_bottom(page.log)
                page.close()

    def test_wide_task_page_preserves_full_width_account_card(self):
        page = self.keep(TaskPage(NoNetworkApi(), "/bili-vip", "B站"))
        page.resize(1000, 720)
        page.show()
        self.app.processEvents()
        self.assertFalse(page._compact_overview)
        self.assertEqual(page.account_card.parentWidget(), page._overview)
        self.assertGreater(page.account_card.width(), page.log.width())
        page.resize(650, 330)
        self.app.processEvents()
        self.assertTrue(page._compact_overview)
        page.resize(1000, 720)
        self.app.processEvents()
        self.assertFalse(page._compact_overview)
        self.assertEqual(page.account_card.parentWidget(), page._overview)

    def test_run_blocks_repeated_submission_while_save_start_or_execution_is_pending(self):
        class DeferredApi:
            def __init__(self):
                self.posts = []
                self.callbacks = []

            def post(self, path, callback, *, done=None, **_kwargs):
                self.posts.append(path)
                self.callbacks.append((callback, done))

            def get(self, *_args, **_kwargs):
                pass

            def finish(self):
                callback, done = self.callbacks.pop(0)
                callback({"ok": True})
                if done:
                    done()

        api = DeferredApi()
        page = self.keep(TaskPage(api, "/bili-vip", "B站"))
        page.settings.set_config({"cookie_source": "manual", "cookie": "fixture", "sign_enable": True})
        page.config_loaded = True
        self.assertTrue(page.run())
        self.assertFalse(page.run())
        self.assertEqual(api.posts, ["/bili-vip/api/save"])
        api.finish()
        self.assertFalse(page.run())
        self.assertEqual(api.posts, ["/bili-vip/api/save", "/bili-vip/api/run"])
        api.finish()
        self.assertFalse(page.run())
        self.assertEqual(len(api.posts), 2)

    def test_amap_and_chat_export_logs_use_the_right_hand_pane(self):
        for page in (AmapPage(NoNetworkApi()), ExportPage(NoNetworkApi(), "/bili-chat", "B站聊天"), DouyinPage(NoNetworkApi())):
            with self.subTest(page=type(page).__name__):
                self.keep(page)
                log = page.run_log if isinstance(page, AmapPage) else page.logs
                right = page.log_splitter.widget(1)
                self.assertEqual(page.log_splitter.orientation(), Qt.Orientation.Horizontal)
                self.assertTrue(right.isAncestorOf(log))
                self.assertIsInstance(log, RuntimeLog)
                if isinstance(page, AmapPage):
                    page._state_loaded({"automation": {"logs": [
                        {"time": "11:00:00", "message": "最新\n\n"},
                        {"time": "10:00:00", "message": "较早"},
                    ]}})
                    self.assertEqual(log.toPlainText(), "10:00:00 较早\n11:00:00 最新")
                elif isinstance(page, ExportPage):
                    data = {"logs": [{"seq": 2, "line": "最新\n"}, {"seq": 1, "line": "较早"}]}
                    page.show_logs(data)
                    page.show_logs(data)
                    self.assertEqual(log.toPlainText(), "较早\n最新")
                else:
                    page.show_log({"log": "较早\n\n最新\n"})
                    self.assertEqual(log.toPlainText(), "较早\n最新")
                if not isinstance(page, AmapPage):
                    page.findChild(QTabWidget).setCurrentIndex(1)
                page.resize(880, 560)
                page.show()
                self.app.processEvents()
                self.assertEqual(page.height(), 560)
                self.assertGreaterEqual(log.width(), 220)


if __name__ == "__main__":
    unittest.main()
