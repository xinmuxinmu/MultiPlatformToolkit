"""The combined music page keeps per-platform controls behind one entry."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication
from app.desktop.music_signin_page import MusicSigninPage


class MusicSigninPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.page = MusicSigninPage(Mock())
        self.addCleanup(self.page.deleteLater)

    def test_platforms_are_available_as_clear_inner_tabs(self):
        self.assertEqual([page.prefix for page in self.page.pages],
                         ["/qq", "/netease-fans", "/kugou"])
        self.assertEqual(self.page.platform_tabs.count(), 3)
        self.assertEqual([self.page.platform_tabs.tabText(index) for index in range(3)],
                         ["QQ 音乐", "网易云音乐", "酷狗音乐"])

    def test_one_action_runs_each_loaded_platform_page(self):
        for page in self.page.pages:
            page.config_loaded = True
        self.page._update_controls()
        self.assertTrue(self.page.run_all_button.isEnabled())
        with (patch.object(self.page.pages[0], "run") as qq_run,
              patch.object(self.page.pages[1], "run") as netease_run,
              patch.object(self.page.pages[2], "run") as kugou_run):
            self.page.run_all_button.click()
            for run in (qq_run, netease_run, kugou_run):
                run.assert_called_once_with()
        self.assertFalse(self.page.run_all_button.isEnabled())
        self.page._launch_timer.stop()

    def test_unified_action_waits_until_all_platforms_load(self):
        self.page.pages[0].config_loaded = True
        self.page.pages[1].config_loaded = True
        self.page._update_controls()
        self.assertFalse(self.page.run_all_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
