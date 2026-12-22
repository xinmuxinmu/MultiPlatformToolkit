import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.account_center import cookies as cookie_accounts  # noqa: E402
from modules.bilibili_vip import core, routes  # noqa: E402


class BiliVipAccountSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config_path = self.root / "bili-vip.json"
        self.store_path = self.root / "accounts.json"
        self.chat_home = self.root / "bili-chat"
        self.patches = [
            patch.object(core, "CONFIG_PATH", self.config_path),
            patch.object(core, "BILI_CHAT_HOME", self.chat_home),
            patch.object(cookie_accounts, "STORE_PATH", self.store_path),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def write_config(self, **values):
        config = {**core.DEFAULT_CONFIG, **values}
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        return config

    def test_manual_source_uses_the_active_managed_cookie_and_survives_reload(self):
        self.write_config(cookie_source="manual", cookie="SESSDATA=old")
        account = cookie_accounts.create_account(
            "bili_vip", "工作账号", {"cookie": "SESSDATA=managed; bili_jct=csrf"})

        config = core.load_config()

        self.assertEqual(config["cookie_source"], "manual")
        self.assertEqual(config["cookie"], "SESSDATA=managed; bili_jct=csrf")
        core.save_config({**config, "cookie": "SESSDATA=updated; bili_jct=new"})
        reloaded = core.load_config()
        self.assertEqual(reloaded["cookie_source"], "manual")
        self.assertEqual(reloaded["cookie"], "SESSDATA=updated; bili_jct=new")
        self.assertEqual(cookie_accounts.active_account_id("bili_vip"), account["id"])

    def test_chat_source_stays_selected_and_task_uses_the_selected_chat_login(self):
        self.write_config(cookie_source="bili_chat", bili_chat_account="chat-2")
        cookie_accounts.create_account(
            "bili_vip", "账号库账号", {"cookie": "SESSDATA=managed; bili_jct=csrf"})
        chat_cookie = "SESSDATA=chat; bili_jct=chat-csrf"
        with patch.object(core, "cookie_from_bili_chat", return_value=chat_cookie), \
                patch.object(core, "bili_chat_accounts", return_value=[
                    {"id": "chat-2", "name": "聊天账号", "nickname": "聊天账号"}
                ]):
            config = core.load_config()
            client = core.VipBigPoint(config, lambda *_: None)._client()

        self.assertEqual(config["cookie_source"], "bili_chat")
        self.assertEqual(client.cookie, chat_cookie)

    def test_legacy_manual_cookie_migrates_into_the_shared_account_store(self):
        legacy = "SESSDATA=legacy; bili_jct=legacy-csrf"
        self.write_config(cookie_source="manual", cookie=legacy)

        config = core.load_config()

        self.assertEqual(config["cookie_source"], "manual")
        self.assertEqual(config["cookie"], legacy)
        self.assertEqual(cookie_accounts.get_credentials("bili_vip"), {"cookie": legacy})

    def test_state_hides_cookie_without_overriding_the_selected_source(self):
        config = {**core.DEFAULT_CONFIG, "cookie_source": "manual",
                  "cookie": "SESSDATA=private; bili_jct=private-csrf"}
        managed = {"platform": "bili_vip", "active_id": "managed-1",
                   "accounts": [{"id": "managed-1", "name": "主账号",
                                  "active": True,
                                  "credential_fields": ["cookie"]}]}
        with patch.object(core, "load_config", return_value=config), \
                patch.object(core, "load_state", return_value={}), \
                patch.object(cookie_accounts, "list_accounts", return_value=managed):
            result = routes.state()

        self.assertEqual(result["config"]["cookie_source"], "manual")
        self.assertEqual(result["config"]["cookie"], "")
        self.assertNotIn("private", repr(result))


if __name__ == "__main__":
    unittest.main()
