import unittest
from unittest.mock import patch

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import music_promotion, routes


class MusicPromotionRefreshRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = unittest.mock.Mock()
        self.client.sign_status.return_value = {"signed": True}
        self.cached = {}

    def call_refresh(self, history_result):
        getter_patch = patch.object(
            routes.music_promotion, "get_user_free_light_history",
            side_effect=history_result if isinstance(history_result, Exception) else None,
            return_value=None if isinstance(history_result, Exception) else history_result)
        with (patch.object(routes.core, "load_music", return_value={"cookie": "test-cookie"}),
              patch.object(routes.core, "refresh_medals", return_value={"total": 2}),
              patch.object(routes.core, "MusicClient", return_value=self.client),
              getter_patch,
              patch.object(routes.core, "load_state", return_value={"kept": True}),
              patch.object(routes.core, "save_state", side_effect=self.cached.update)):
            return routes.refresh()

    def test_refresh_caches_read_only_history_separately(self):
        history = {"has_free_light_record": True, "request_succeeded": True,
                   "reward_verified": False}
        result = self.call_refresh(history)

        self.assertTrue(result["ok"])
        self.assertEqual(result["medal"], {"total": 2})
        self.assertEqual(result["sign"]["signed"], True)
        self.assertEqual(result["music_promotion"]["has_free_light_record"], True)
        self.assertFalse(result["music_promotion"]["reward_verified"])
        self.assertEqual(self.cached["music_promotion"]["has_free_light_record"], True)
        self.assertTrue(self.cached["kept"])

    def test_history_failure_does_not_fail_other_read_only_refreshes(self):
        result = self.call_refresh(music_promotion.MusicPromotionError(
            "音乐推历史查询未成功，未重试", error_source="business", error_code=7))

        self.assertTrue(result["ok"])
        self.assertEqual(result["medal"], {"total": 2})
        self.assertTrue(result["sign"]["signed"])
        self.assertFalse(result["music_promotion"]["request_succeeded"])
        self.assertFalse(result["music_promotion"]["reward_verified"])
        self.assertIn("music_promotion", self.cached)


if __name__ == "__main__":
    unittest.main()
