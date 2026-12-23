"""提现授权的保存、账号匹配和缺失提示；不执行真实提现。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import core, kugou_withdraw, login


class WithdrawAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="withdraw_auth_")
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        for name, value in (("HOME", home), ("CONFIG_PATH", home / "config.json"),
                            ("STATE_PATH", home / "state.json")):
            p = patch.object(core, name, value)
            p.start()
            self.addCleanup(p.stop)
        for name in ("_RAW_ACCOUNTS", "_LOG", "ACC"):
            p = patch.object(kugou_withdraw, name, getattr(kugou_withdraw, name))
            p.start()
            self.addCleanup(p.stop)

    def test_empty_openid_does_not_consume_nickname(self):
        kugou_withdraw._RAW_ACCOUNTS = "我的号#tok#123##昵称"
        account = kugou_withdraw.parse_accounts()[0]
        self.assertEqual(account["openid"], "")
        self.assertEqual(account["nickname"], "昵称")

    def test_legacy_empty_device_fields_keep_openid_position(self):
        mid = "0123456789abcdef0123456789abcdef01234567"
        kugou_withdraw._RAW_ACCOUNTS = f"我的号#tok#123#{mid}###o_valid#昵称"
        account = kugou_withdraw.parse_accounts()[0]
        self.assertEqual(account["openid"], "o_valid")
        self.assertEqual(account["nickname"], "昵称")

    def test_supplemental_auth_matches_userid(self):
        kugou_withdraw._RAW_ACCOUNTS = "甲#tok1#1##甲昵称\n乙#tok2#2##乙昵称"
        accounts = kugou_withdraw.parse_accounts("2#o_two#新昵称")
        self.assertEqual([a["openid"] for a in accounts], ["", "o_two"])
        self.assertEqual(accounts[1]["nickname"], "新昵称")

    def test_supplemental_auth_is_masked_and_blank_save_preserves(self):
        core.save_config("kugou_withdraw", {"accounts": "号#tok#1##",
                                            "wechat_auth": "1#o_saved"})
        public = core.save_config("kugou_withdraw", {"accounts": "", "wechat_auth": ""})
        self.assertEqual(public["wechat_auth"], "")
        self.assertTrue(public["has_wechat_auth"])
        self.assertEqual(core.load_config("kugou_withdraw")["wechat_auth"], "1#o_saved")

    def test_qr_result_saves_openid_when_present(self):
        with patch.object(login, "_login_get", return_value={"data": {
                "status": 4, "token": "tok", "userid": "123",
                "wechat": {"openid": "o_returned"}}}), \
                patch.object(kugou_withdraw, "probe_token", return_value=(True, "", {})):
            result = login.qr_poll("kugou_withdraw", "qr-key")
        self.assertTrue(result["has_openid"])
        self.assertNotIn("o_returned", str(result))
        self.assertIn("#123#o_returned#", core.load_config("kugou_withdraw")["accounts"])

    def test_missing_auth_never_calls_withdraw(self):
        logs = []
        with patch.object(kugou_withdraw, "do_withdraw_all") as withdraw:
            result = kugou_withdraw.run({"accounts": "号#tok#123##昵称"}, logs.append)
        withdraw.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertIn("123#openid", result["accounts"][0]["error"])

    def test_saved_auth_reused_on_next_qr_login(self):
        core.save_config("kugou_withdraw", {"wechat_auth": "123#o_saved"})
        with patch.object(kugou_withdraw, "probe_token", return_value=(True, "", {})):
            result = login._finish_kugou_withdraw_login("tok", "123")
        self.assertTrue(result["has_openid"])
        self.assertIn("#123#o_saved#", core.load_config("kugou_withdraw")["accounts"])


if __name__ == "__main__":
    unittest.main()
