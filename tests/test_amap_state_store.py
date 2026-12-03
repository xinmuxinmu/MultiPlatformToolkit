"""Bounded Windows atomic-state replacement recovery (no live calls)."""
import errno
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.amap import core


def windows_permission_error(code):
    error = PermissionError(errno.EACCES, "synthetic private diagnostic")
    error.winerror = code
    return error


class AmapStateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = core.AmapService(self.temp.name, client=Mock(), login=Mock())
        self.original = b'{"original":true}\n'
        self.service.path.write_bytes(self.original)
        self.state = core._default()
        self.state["automation"]["message"] = "新记录"

    def assert_preserved_and_cleaned(self):
        self.assertEqual(self.service.path.read_bytes(), self.original)
        self.assertEqual(list(self.service.path.parent.glob(".amap-*.tmp")), [])

    def test_transient_windows_denial_retries_same_atomic_file_then_recovers(self):
        real_replace = core.os.replace
        for code in (5, 32, 33):
            with self.subTest(winerror=code):
                self.service.path.write_bytes(self.original)
                sources = []

                def replace(source, destination):
                    sources.append(source)
                    self.assertEqual(json.loads(source.read_text(encoding="utf-8")), self.state)
                    self.assertEqual(destination, self.service.path)
                    if len(sources) == 1:
                        self.assertEqual(destination.read_bytes(), self.original)
                        raise windows_permission_error(code)
                    return real_replace(source, destination)

                with patch.object(core.os, "replace", side_effect=replace) as replacement, \
                        patch.object(core.time, "sleep") as sleep:
                    self.service._save(self.state)
                self.assertEqual(replacement.call_count, 2)
                self.assertEqual(sources[0], sources[1])
                sleep.assert_called_once()
                self.assertGreater(sleep.call_args.args[0], 0)
                self.assertEqual(json.loads(self.service.path.read_text(encoding="utf-8")), self.state)
                self.assertEqual(list(self.service.path.parent.glob(".amap-*.tmp")), [])

    def test_persistent_windows_denial_is_bounded_preserves_original_and_cleans_temp(self):
        with patch.object(core.os, "replace", side_effect=windows_permission_error(5)) as replacement, \
                patch.object(core.time, "sleep") as sleep:
            with self.assertRaises(core.AmapError) as caught:
                self.service._save(self.state)
        self.assertEqual(str(caught.exception), "无法保存高德本地记录，请检查数据目录。")
        self.assertGreater(replacement.call_count, 1)
        self.assertLessEqual(replacement.call_count, 5)
        self.assertEqual(sleep.call_count, replacement.call_count - 1)
        self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 0.5)
        self.assertEqual(len({call.args[0] for call in replacement.call_args_list}), 1)
        self.assert_preserved_and_cleaned()

    def test_other_os_errors_fail_immediately_without_retry(self):
        errors = (OSError(errno.EIO, "synthetic private diagnostic"),
                  PermissionError(errno.EACCES, "synthetic private diagnostic"),
                  windows_permission_error(87))
        for error in errors:
            with self.subTest(error_type=type(error).__name__, winerror=getattr(error, "winerror", None)):
                with patch.object(core.os, "replace", side_effect=error) as replacement, \
                        patch.object(core.time, "sleep") as sleep:
                    with self.assertRaises(core.AmapError) as caught:
                        self.service._save(self.state)
                self.assertEqual(str(caught.exception), "无法保存高德本地记录，请检查数据目录。")
                replacement.assert_called_once()
                sleep.assert_not_called()
                self.assert_preserved_and_cleaned()


if __name__ == "__main__":
    unittest.main()
