"""The sidebar header owns its clicks while navigation scrolls beneath it."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget
from app.desktop import theme
from app.desktop.window import Sidebar


class ClickSink(QWidget):
    def __init__(self):
        super().__init__()
        self.presses = 0

    def mousePressEvent(self, event):
        self.presses += 1
        super().mousePressEvent(event)


class SidebarHitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        theme.apply_theme("dark")
        self.host = ClickSink()
        self.host.resize(228, 560)
        self.pick = Mock()
        specs = [(f"工具 {index}", "每日任务", "table", QWidget) for index in range(30)]
        self.side = Sidebar(specs, self.pick, Mock(), Mock(), defer_navigation=True)
        layout = QHBoxLayout(self.host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.side)
        self.host.show()
        self.side.populate_navigation()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def click_at(self, point):
        global_point = self.side.mapToGlobal(point)
        target = self.application.widgetAt(global_point)
        self.assertIsNotNone(target)
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.mapFromGlobal(global_point))
        return target

    def test_brand_and_header_gaps_do_not_navigate_or_propagate_clicks(self):
        title_point = self.side.brand_title.mapTo(self.side, self.side.brand_title.rect().center())
        points = [title_point, QPoint(8, 20), QPoint(110, self.side.header.height() - 4)]
        for point in points:
            with self.subTest(point=point):
                target = self.click_at(point)
                self.assertTrue(target is self.side.header or self.side.header.isAncestorOf(target))
        self.pick.assert_not_called()
        self.assertEqual(self.host.presses, 0)

    def test_header_stays_above_navigation_after_scrolling_resizing_and_theme_change(self):
        for appearance in ("light", "dark"):
            theme.apply_theme(appearance)
            for height in (560, 820, 480):
                self.host.resize(228, height)
                self.application.processEvents()
                scroll = self.side.navigation_scroll
                for position in (0, scroll.verticalScrollBar().maximum()):
                    scroll.verticalScrollBar().setValue(position)
                    self.application.processEvents()
                    self.assertLess(self.side.header.geometry().bottom(), scroll.geometry().top())
                    for y in range(8, self.side.header.height() - 4, 12):
                        point = QPoint(8, y)
                        target = self.click_at(point)
                        self.assertFalse(scroll is target or scroll.isAncestorOf(target))
        self.pick.assert_not_called()
        self.assertEqual(self.host.presses, 0)

    def test_search_receives_input_and_enter_still_selects_a_visible_tool(self):
        point = self.side.search.mapTo(self.side, self.side.search.rect().center())
        self.assertIs(self.click_at(point), self.side.search)
        QTest.keyClicks(self.side.search, "29")
        self.pick.assert_not_called()
        self.assertEqual([index for index, button in self.side.buttons if not button.isHidden()], [29])
        QTest.keyClick(self.side.search, Qt.Key.Key_Return)
        self.pick.assert_called_once_with(29)

    def test_navigation_placeholder_is_hidden_before_deferred_destruction(self):
        side = Sidebar([], Mock(), Mock(), Mock(), parent=self.host, defer_navigation=True)
        side.show()
        placeholder = side.navigation_placeholder
        self.assertTrue(placeholder.isVisible())
        side.populate_navigation()
        self.assertTrue(placeholder.isHidden())


if __name__ == "__main__":
    unittest.main()
