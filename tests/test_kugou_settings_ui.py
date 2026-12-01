"""Offline regressions for Kugou client selection and medal task controls."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox

from app.desktop.task_components import TaskPicker
from app.desktop.task_page import TaskPage


def state(*, automatic=True):
    return {
        "config": {"platform": "standard", "auto_all_nonpaid": automatic,
                   "medal_task_ids": ["share"], "listen_enable": True},
        "cached": {"medal": {"tasks": [
            {"task_id": "share", "name": "分享动态", "finish": 0, "need": 1},
            {"task_id": "calendar", "name": "日历提醒", "finish": 0, "need": 1},
            {"task_id": "buy_gift", "name": "购买礼包", "finish": 0, "need": 1},
            {"task_id": "completed", "name": "已完成任务", "finish": 1, "need": 1},
        ]}},
        "running": False,
    }


class FakeApi:
    def __init__(self, value):
        self.value = deepcopy(value)
        self.calls = []

    def get(self, path, callback, **_):
        self.calls.append(("GET", path, None))
        if path != "/kugou/api/state":
            raise AssertionError("Unexpected request: " + path)
        callback(deepcopy(self.value))

    def post(self, path, callback, *, body=None, done=None, **_):
        self.calls.append(("POST", path, deepcopy(body)))
        if path != "/kugou/api/save":
            raise AssertionError("Unexpected request: " + path)
        self.value["config"] = deepcopy(body)
        callback({"ok": True})
        if done:
            done()


class KugouSettingsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widgets = []

    def tearDown(self):
        for widget in self.widgets:
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def page(self, *, automatic=True):
        api = FakeApi(state(automatic=automatic))
        page = TaskPage(api, "/kugou", "酷狗音乐")
        self.widgets.append(page)
        page.refresh()
        return page, api

    @staticmethod
    def task(picker, identifier):
        return next(picker.tree.topLevelItem(i)
                    for i in range(picker.tree.topLevelItemCount())
                    if picker.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) == identifier)

    def assert_task_modes(self, picker, automatic):
        for identifier in ("share", "calendar", "buy_gift", "completed"):
            enabled = bool(self.task(picker, identifier).flags() & Qt.ItemFlag.ItemIsEnabled)
            self.assertEqual(enabled, not automatic and identifier in ("share", "calendar"), identifier)

    def test_programmatic_mode_updates_are_silent_and_preserve_selection(self):
        current = state()
        picker = TaskPicker("/kugou")
        self.widgets.append(picker)
        picker.set_state(current, current["config"])
        item_events, changes = [], []
        picker.tree.itemChanged.connect(lambda *args: item_events.append(args))
        picker.changed.connect(lambda: changes.append(True))

        for automatic in (False, False, True, True, False):
            with self.subTest(automatic=automatic):
                picker.update_mode({"auto_all_nonpaid": automatic})
                self.assert_task_modes(picker, automatic)
                self.assertFalse(picker._dirty)
                self.assertFalse(picker.tree.signalsBlocked())
                self.assertEqual(item_events, [])
                self.assertEqual(changes, [])
                self.assertEqual(self.task(picker, "share").checkState(0), Qt.CheckState.Checked)
                self.assertEqual(self.task(picker, "calendar").checkState(0), Qt.CheckState.Unchecked)

    def test_mode_update_preserves_existing_signal_block(self):
        current = state()
        picker = TaskPicker("/kugou")
        self.widgets.append(picker)
        picker.set_state(current, current["config"])
        picker.tree.blockSignals(True)
        picker.update_mode({"auto_all_nonpaid": False})
        self.assertTrue(picker.tree.signalsBlocked())
        self.assert_task_modes(picker, False)
        self.assertFalse(picker._dirty)

    def test_client_switch_marks_one_edit_and_saves_concept_platform(self):
        page, api = self.page()
        combo = page.settings.findChild(QComboBox, "config_platform")
        self.assertIsNotNone(combo)
        for platform in ("lite", "standard", "lite"):
            revision = page._revision
            combo.setCurrentIndex(combo.findData(platform))
            self.assertEqual(page._revision, revision + 1)
            self.assertTrue(page._dirty)
            self.assertFalse(page.task_picker._dirty)
            self.assertEqual(page.current_config()["platform"], platform)
            self.assert_task_modes(page.task_picker, True)
        page.refresh()
        self.assertEqual(page.current_config()["platform"], "lite")
        page.save()
        self.assertEqual(api.calls[-1][0:2], ("POST", "/kugou/api/save"))
        self.assertEqual(api.calls[-1][2]["platform"], "lite")
        self.assertEqual(api.calls[-1][2]["medal_task_ids"], ["share"])
        self.assertFalse(page._dirty)
        self.assertFalse(page.task_picker._dirty)

    def test_manual_task_selection_survives_client_and_mode_changes(self):
        page, api = self.page(automatic=False)
        picker = page.task_picker
        for identifier, checked in (("share", False), ("calendar", True)):
            revision = page._revision
            self.task(picker, identifier).setCheckState(0, Qt.CheckState.Checked if checked
                                                       else Qt.CheckState.Unchecked)
            self.assertEqual(page._revision, revision + 1)
        self.assertTrue(picker._dirty)
        combo = page.settings.findChild(QComboBox, "config_platform")
        automatic = page.settings.findChild(QCheckBox, "config_auto_all_nonpaid")
        revision = page._revision
        combo.setCurrentIndex(combo.findData("lite"))
        self.assertEqual(page._revision, revision + 1)
        for enabled in (True, False, True, False):
            revision = page._revision
            automatic.setChecked(enabled)
            self.assertEqual(page._revision, revision + 1)
            self.assert_task_modes(picker, enabled)
            self.assertEqual(page.current_config()["medal_task_ids"], ["calendar"])
        page.refresh()
        self.assertEqual(page.current_config()["medal_task_ids"], ["calendar"])
        page.save()
        self.assertEqual(api.calls[-1][2]["medal_task_ids"], ["calendar"])
        self.assertEqual(api.calls[-1][2]["platform"], "lite")
        self.assertFalse(picker._dirty)


if __name__ == "__main__":
    unittest.main()
