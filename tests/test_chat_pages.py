import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton  # noqa: E402
from app.desktop.chat_pages import MessagePane, _message_side  # noqa: E402


class MessagePaneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.pane = MessagePane()

    def tearDown(self):
        self.pane.close()
        self.pane.deleteLater()
        self.application.processEvents()

    def first_bubble(self):
        row = self.pane.message_layout.itemAt(0).widget()
        return row.findChild(QFrame)

    def test_direction_uses_explicit_markers_and_leaves_platform_ids_neutral(self):
        self.assertEqual(_message_side({"is_self": True}), "outgoing")
        self.assertEqual(_message_side({"direction": "incoming"}), "incoming")
        self.assertEqual(_message_side({"is_self": False}), "neutral")
        self.assertEqual(_message_side({"from": "928374", "fromName": "Alice"}), "neutral")
        self.assertEqual(_message_side({"from": "me", "fromName": "我"}), "outgoing")

    def test_messages_render_as_full_wrapping_bubbles_and_keep_paging_controls(self):
        full_text = "长消息内容 " * 250
        self.pane.show_rows(
            [{"fromName": "Alice", "from": "uid-1", "text": full_text, "ts": 1700000000}],
            label="第 2 页 · 1 条", older=True, newer=True,
        )

        self.assertFalse(hasattr(self.pane, "table"))
        self.assertTrue(self.pane.previous.isEnabled())
        self.assertTrue(self.pane.next.isEnabled())
        labels = self.first_bubble().findChildren(QLabel)
        body = next(label for label in labels if label.text() == full_text)
        self.assertTrue(body.wordWrap())
        self.assertEqual(self.pane.position.text(), "第 2 页 · 1 条")
        self.assertEqual(self.first_bubble().property("messageBubble"), "neutral")

    def test_attachment_button_opens_the_message_file_inside_account_root(self):
        with tempfile.TemporaryDirectory() as temp:
            media = Path(temp) / "photo.png"
            media.write_bytes(b"local fixture")
            self.pane.show_rows([{"from": "me", "text": "图片", "pics": [media.name]}], root=temp)
            open_button = next(
                button for button in self.pane.findChildren(QPushButton)
                if button.text().startswith("打开图片")
            )
            with patch("app.desktop.chat_pages.QDesktopServices.openUrl") as open_url:
                open_button.click()
            open_url.assert_called_once()

    def test_unknown_direction_is_centered_and_empty_pages_have_a_message(self):
        self.pane.show_rows([{"fromName": "成员 123", "from": "123", "text": "你好"}])
        row_layout = self.pane.message_layout.itemAt(0).widget().layout()
        self.assertEqual(row_layout.count(), 3)
        self.assertTrue(row_layout.itemAt(0).spacerItem())
        self.assertTrue(row_layout.itemAt(2).spacerItem())

        self.pane.show_rows([])
        empty = self.pane.message_layout.itemAt(0).widget()
        self.assertEqual(empty.text(), "此页没有消息")


if __name__ == "__main__":
    unittest.main()
