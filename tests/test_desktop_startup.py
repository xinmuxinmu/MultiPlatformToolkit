"""Lazy desktop pages keep navigation, settings and unsaved edits intact."""
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget
from app.desktop import window as desktop


class FakeApi(QObject):
    error = Signal(str)

    def __init__(self, base_url, parent=None):
        super().__init__(parent)
        self.base_url = base_url
        self.calls = []
        self.headers = {}

    def get(self, path, callback=None, **kwargs):
        self.calls.append(path)


class DesktopStartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.settings = {"theme": "dark", "headless": False, "lang": "zh"}
        for target, value in (("Api", FakeApi), ("load_settings", lambda: dict(self.settings)),
                              ("install_gui_gc", lambda app: None)):
            patcher = patch.object(desktop, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = desktop.DesktopWindow("http://127.0.0.1:9")
        self.addCleanup(self.cleanup_window)

    def cleanup_window(self, window=None):
        window = self.window if window is None else window
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def page_index(self, name):
        return next(i for i, spec in enumerate(self.window.specs) if spec[0] == name)

    def test_startup_creates_only_the_initial_page(self):
        self.assertEqual(self.window.pages.count(), len(self.window.specs))
        self.assertEqual(set(self.window._loaded_pages), {0})
        self.assertEqual(self.window.api.calls, ["/ai-gateway/api/state", "/ai-gateway/api/key"])
        self.assertTrue(self.window.side.account_button.isEnabled())
        for index in range(1, self.window.pages.count()):
            self.assertIs(type(self.window.pages.widget(index)), QWidget)

    def test_navigation_groups_and_music_platform_entry_follow_user_tasks(self):
        names = [(name, group) for name, group, _, _ in self.window.specs]
        self.assertEqual(names[0], ("AI 账号与反代", "AI 接入"))
        self.assertEqual(names[1], ("火花续期", "AI 接入"))
        daily = [name for name, group in names if group == "每日任务"]
        self.assertEqual(daily[:3], ["音乐平台签到", "平台任务", "AI 工具签到"])
        self.assertNotIn("一键签到", daily)
        self.assertIn(("福利签到", "每日任务"), names)
        self.assertFalse({"B站大会员", "小黑盒", "抖音粉丝团"} & set(daily))
        self.assertEqual(next(group for name, group in names if name == "StarSky"), "每日任务")
        self.assertIn(("高德地图", "每日任务"), names)
        self.assertEqual(self.window.settings_index,
                         next(i for i, spec in enumerate(self.window.specs) if spec[0] == "全局设置"))

    def test_every_sidebar_page_opens_at_its_original_index(self):
        for index, (name, group, icon, factory) in enumerate(self.window.specs):
            with self.subTest(name=name):
                self.window.select_page(index)
                self.assertEqual(self.window.pages.currentIndex(), index)
                self.assertIs(self.window.pages.currentWidget(), self.window._loaded_pages[index])
                self.assertEqual(self.window.pages.count(), len(self.window.specs))
                self.assertEqual(self.window.side.current, index)
                self.assertIn(name, self.window.top.breadcrumb.text())

    def test_returning_to_a_page_preserves_unsaved_controls(self):
        music_index = self.page_index("音乐平台签到")
        self.window.select_page(music_index)
        page = self.window.pages.currentWidget()
        page.pages[0].result_view.setPlainText("保留的结果")
        self.window.select_page(0)
        self.window.select_page(music_index)
        self.assertIs(self.window.pages.currentWidget(), page)
        self.assertEqual(page.pages[0].result_view.toPlainText(), "保留的结果")

    def test_one_click_checkin_lives_inside_welfare_page(self):
        welfare_index = self.page_index("福利签到")
        self.window.select_page(welfare_index)
        page = self.window.pages.currentWidget()
        self.assertEqual(page.content_stack.indexOf(page.right_splitter), 0)
        # 三个签到平台不再是顶部页签：放在右侧内容区，由左侧平台列表末尾的条目切换
        self.assertFalse(hasattr(page, "tabs"))
        self.assertEqual(list(page.signin_pages), ["weibo", "pojie", "tieba"])
        self.assertEqual([page.content_stack.widget(i) for i in (1, 2, 3)],
                         [page.signin_pages[key] for key in ("weibo", "pojie", "tieba")])
        self.assertFalse(hasattr(page, "signin_page"))
        self.assertNotIn("一键签到", [name for name, *_ in self.window.specs])
        for key, page_widget in page.signin_pages.items():
            self.assertTrue(page_widget.batch_enabled(), key)
            self.assertEqual(page_widget.task_switch.key, key)
        self.window.side.filter("一键签到")
        visible = [button.text() for _, button in self.window.side.buttons if not button.isHidden()]
        self.assertEqual(visible, ["福利签到"])

    def test_theme_change_before_and_after_opening_settings(self):
        self.window.apply_theme("light")
        self.assertNotIn(self.window.settings_index, self.window._loaded_pages)
        self.settings["theme"] = "light"
        self.window.select_page(self.window.settings_index)
        settings_page = self.window.pages.currentWidget()
        self.assertEqual(settings_page.theme.currentData(), "light")
        self.window.apply_theme("dark")
        self.assertEqual(settings_page.theme.currentData(), "dark")

    def test_native_theme_does_not_enumerate_all_system_fonts(self):
        app = SimpleNamespace(platformName=lambda: "windows", setStyle=Mock(),
                              setPalette=Mock(), setStyleSheet=Mock())
        with (patch.object(desktop.theme, "_fonts_ready", False),
              patch.object(desktop.theme, "_dark", False),
              patch.object(desktop.theme, "stylesheet", return_value=""),
              patch.object(desktop.theme.QFontDatabase, "families",
                           side_effect=AssertionError("native startup must not scan every font"))):
            desktop.theme.apply_theme("dark", app)
        app.setStyle.assert_called_once_with("Fusion")
        app.setPalette.assert_called_once()
        app.setStyleSheet.assert_called_once_with("")

    def test_deferred_navigation_build_preserves_selected_page_and_search(self):
        window = desktop.DesktopWindow("http://127.0.0.1:9", defer_navigation=True)
        self.addCleanup(self.cleanup_window, window)
        self.assertFalse(window.side._navigation_built)
        window.select_page(2)
        window.side.search.setText("网易")
        self.assertEqual(window.side.buttons, [])
        window.side.populate_navigation()
        self.assertTrue(window.side._navigation_built)
        self.assertEqual(window.side.current, 2)
        checked = [index for index, button in window.side.buttons if button.isChecked()]
        visible = [button.text() for _, button in window.side.buttons if not button.isHidden()]
        self.assertEqual(checked, [2])
        self.assertEqual(visible, ["音乐平台签到"])

    def test_poll_only_reaches_the_current_page(self):
        self.window.select_page(1)
        initial = self.window.pages.currentWidget()
        self.window.select_page(2)
        current = self.window.pages.currentWidget()
        with patch.object(initial, "poll") as initial_poll, patch.object(current, "poll") as current_poll:
            self.window.poll()
        initial_poll.assert_not_called()
        current_poll.assert_called_once_with()

    def test_search_finds_combined_page_by_original_platform_names(self):
        for name in ("B站大会员", "小黑盒", "抖音粉丝团", "汽水音乐"):
            with self.subTest(name=name):
                self.window.side.filter(name)
                visible = [button.text() for _, button in self.window.side.buttons if not button.isHidden()]
                self.assertEqual(visible, ["平台任务"])

    def test_account_manager_is_reachable_from_the_sidebar(self):
        with patch("app.desktop.account_manager_dialog.AccountManagerDialog") as dialog_type:
            self.window.side.account_button.click()
        dialog_type.assert_called_once_with(self.window.api, self.window)
        dialog_type.return_value.exec.assert_called_once_with()

    def pending_window(self):
        service = SimpleNamespace(ready=threading.Event(), error="", start=Mock())
        ready, failed, closed = Mock(), Mock(), Mock()
        window = desktop.DesktopWindow("http://127.0.0.1:9", service=service,
                                       on_ready=ready, on_error=failed, on_close=closed)
        self.addCleanup(self.cleanup_window, window)
        return window, service, ready, failed, closed

    def test_pending_service_keeps_window_responsive_without_sending_requests(self):
        window, service, ready, failed, closed = self.pending_window()
        window.show()
        loop = QEventLoop()
        heartbeat = []
        QTimer.singleShot(0, lambda: (heartbeat.append(True), loop.quit()))
        loop.exec()
        self.assertTrue(window.isVisible())
        self.assertEqual(heartbeat, [True])
        self.assertFalse(window.pages.currentWidget().isEnabled())
        self.assertFalse(window.side.account_button.isEnabled())
        self.assertEqual(window.api.calls, [])
        for index in range(len(window.specs)):
            with self.subTest(page=index):
                window.select_page(index)
                window.poll()
                self.assertEqual(window.api.calls, [])
                self.assertEqual(window.pages.currentWidget().isEnabled(), index == window.settings_index)
        ready.assert_not_called()
        failed.assert_not_called()

    def test_service_initialization_starts_after_the_window_paints(self):
        window, service, ready, failed, closed = self.pending_window()
        service.start.side_effect = lambda: self.assertTrue(window.isVisible())
        window.show()
        self.application.processEvents()
        self.application.processEvents()
        service.start.assert_called_once_with()

    def test_shown_callback_fires_once_before_a_fast_close(self):
        shown = Mock()
        window = desktop.DesktopWindow("http://127.0.0.1:9", on_shown=shown)
        self.addCleanup(self.cleanup_window, window)
        window.show()
        shown.assert_called_once_with()
        window.hide()
        window.show()
        shown.assert_called_once_with()
        window.close()

    def test_ready_activates_only_current_page_and_notifies_once(self):
        window, service, ready, failed, closed = self.pending_window()
        music_index = next(i for i, spec in enumerate(window.specs) if spec[0] == "音乐平台签到")
        window.select_page(music_index)
        service.ready.set()
        window.service_status()
        window.service_status()
        self.assertEqual(window.api.calls, ["/qq/api/state"])
        self.assertTrue(window.pages.currentWidget().isEnabled())
        self.assertTrue(window.pages.widget(0).isEnabled())
        ready.assert_called_once_with()
        failed.assert_not_called()
        self.assertFalse(window.startup_timer.isActive())

    def test_settings_and_theme_work_before_service_is_ready(self):
        window, service, ready, failed, closed = self.pending_window()
        window.select_page(window.settings_index)
        self.assertTrue(window.pages.currentWidget().isEnabled())
        window.apply_theme("light")
        self.assertEqual(window.pages.currentWidget().theme.currentData(), "light")
        self.assertEqual(window.api.calls, [])
        service.ready.set()
        window.service_status()
        self.assertTrue(window.side.account_button.isEnabled())
        self.assertEqual(window.api.calls, [])
        window.select_page(0)
        self.assertEqual(window.api.calls, ["/ai-gateway/api/state", "/ai-gateway/api/key"])

    def test_startup_failure_is_visible_and_does_not_activate_business_pages(self):
        window, service, ready, failed, closed = self.pending_window()
        service.error = "测试端口已占用"
        window.service_status()
        window.service_status()
        self.assertEqual(window.api.calls, [])
        self.assertFalse(window.pages.currentWidget().isEnabled())
        self.assertIn(service.error, window.statusBar().currentMessage())
        failed.assert_called_once_with(service.error)
        ready.assert_not_called()

    def test_close_while_starting_stops_gui_timers_and_requests_shutdown(self):
        window, service, ready, failed, closed = self.pending_window()
        window.show()
        window.close()
        self.assertFalse(window.startup_timer.isActive())
        self.assertFalse(window.timer.isActive())
        closed.assert_called_once_with()
        self.assertEqual(window.api.calls, [])


if __name__ == "__main__":
    unittest.main()
