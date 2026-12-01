"""Lazy desktop pages keep navigation, settings and unsaved edits intact."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject, Signal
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

    def cleanup_window(self):
        self.window.close()
        self.window.deleteLater()
        self.application.processEvents()

    def test_startup_creates_only_the_initial_page(self):
        self.assertEqual(self.window.pages.count(), len(self.window.specs))
        self.assertEqual(set(self.window._loaded_pages), {0})
        self.assertEqual(self.window.api.calls, ["/qq/api/state"])
        for index in range(1, self.window.pages.count()):
            self.assertIs(type(self.window.pages.widget(index)), QWidget)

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
        self.window.select_page(1)
        page = self.window.pages.currentWidget()
        page.target_checks["weibo"].setChecked(False)
        self.window.select_page(0)
        self.window.select_page(1)
        self.assertIs(self.window.pages.currentWidget(), page)
        self.assertFalse(page.target_checks["weibo"].isChecked())

    def test_theme_change_before_and_after_opening_settings(self):
        self.window.apply_theme("light")
        self.assertNotIn(15, self.window._loaded_pages)
        self.settings["theme"] = "light"
        self.window.select_page(15)
        settings_page = self.window.pages.currentWidget()
        self.assertEqual(settings_page.theme.currentData(), "light")
        self.window.apply_theme("dark")
        self.assertEqual(settings_page.theme.currentData(), "dark")

    def test_poll_only_reaches_the_current_page(self):
        initial = self.window.pages.currentWidget()
        self.window.select_page(1)
        current = self.window.pages.currentWidget()
        with patch.object(initial, "poll") as initial_poll, patch.object(current, "poll") as current_poll:
            self.window.poll()
        initial_poll.assert_not_called()
        current_poll.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
