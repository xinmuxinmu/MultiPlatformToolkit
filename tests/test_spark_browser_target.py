"""Browser sends require a confirmed target conversation (fully offline)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SparkBrowserTargetTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-browser-target-") as temporary:
            environment = os.environ.copy()
            for key in ("DOUYIN_CHAT_DATA_DIR", "SPARK_HOME"):
                environment.pop(key, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = (
                "import sys; sys.path.insert(0, 'src')\nimport app.paths\n"
                "sys.path.insert(0, 'src/modules/spark')\n"
                "from unittest.mock import Mock, patch\nimport requests\n"
                "requests.sessions.Session.request = Mock(side_effect=AssertionError('Unexpected network request'))\n"
                "from spark_backend import douyin_core as m\n"
                "driver = Mock()\nrow = Mock()\n"
                "driver.find_elements.return_value = [row]\n"
                "sender = m.Douyin(driver)\n"
                "sender.ensure_chat_page = Mock(return_value=True)\n"
                + textwrap.dedent(body))
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, env=environment,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_active_row_without_hidden_id_is_rejected_before_clicking(self):
        self.run_isolated("""
            sender._locate_friend = Mock(return_value={
                'index': 0, 'name': 'friend', 'id': '', 'active': True})
            with patch.object(m.time, 'sleep'):
                ok, message = sender._open_friend('friend')
            assert not ok and message, (ok, message)
            row.click.assert_not_called()
            driver.find_elements.assert_not_called()
        """)

    def test_duplicate_names_without_hidden_ids_are_not_used_as_identity(self):
        self.run_isolated("""
            sender._collect_rows = Mock(return_value=[
                {'index': 0, 'name': '同名好友', 'id': '', 'active': False},
                {'index': 1, 'name': '同名好友', 'id': '', 'active': False},
            ])
            sender._scroll_find_row = Mock(return_value=None)
            with patch.object(m.time, 'sleep'):
                ok, message = sender._open_friend('同名好友')
            assert not ok and message, (ok, message)
            driver.find_elements.assert_not_called()
            row.click.assert_not_called()
        """)

    def test_missing_or_wrong_active_id_after_click_never_allows_send(self):
        self.run_isolated("""
            for active_id in ('', 'another-friend'):
                sender._locate_friend = Mock(return_value={
                    'index': 0, 'name': 'friend', 'id': 'target-id', 'active': False})
                sender._current_conversation_id = Mock(return_value=active_id)
                row.reset_mock()
                with patch.object(m.time, 'sleep'):
                    ok, message = sender._open_friend('friend', 'target-id')
                assert not ok and message, (active_id, ok, message)
                row.click.assert_called_once_with()
                assert sender._current_conversation_id.call_count >= 1
        """)

    def test_delayed_matching_active_id_allows_continuation_after_confirmation(self):
        self.run_isolated("""
            sender._locate_friend = Mock(return_value={
                'index': 0, 'name': 'friend', 'id': 'target-id', 'active': False})
            sender._current_conversation_id = Mock(side_effect=['', 'old-friend', 'target-id'])
            with patch.object(m.time, 'sleep'):
                ok, message = sender._open_friend('friend', 'target-id')
            assert ok and message is None, (ok, message)
            assert sender._current_conversation_id.call_count == 3
            row.click.assert_called_once_with()
        """)

    def test_matching_active_conversation_is_reused_without_clicking(self):
        self.run_isolated("""
            sender._locate_friend = Mock(return_value={
                'index': 0, 'name': 'friend', 'id': 'target-id', 'active': True})
            with patch.object(m.time, 'sleep'):
                ok, message = sender._open_friend('friend', 'target-id')
            assert ok and message is None, (ok, message)
            driver.find_elements.assert_not_called()
            row.click.assert_not_called()
        """)


if __name__ == "__main__":
    unittest.main()
