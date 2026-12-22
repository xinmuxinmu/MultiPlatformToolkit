"""Exercise client setup and key initialization without upstream requests."""
from copy import deepcopy
import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import qrcode

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLineEdit
from app.desktop.ai_gateway_page import AIGatewayPage
from modules.ai_gateway.connection import build_connection_info


BASE = "http://127.0.0.1:18765"
STATE = {
    "base_url": BASE + "/v1",
    "providers": [
        {"id": "workbuddy", "name": "WorkBuddy", "capabilities": {"chat": True}},
        {"id": "trae", "name": "Trae CN", "capabilities": {"chat": True}},
        {"id": "zhipu", "name": "智谱清言", "capabilities": {"chat": True}},
        {"id": "qoder", "name": "Qoder", "capabilities": {"chat": False}},
    ],
    "accounts": [{"id": "account-test", "provider": "workbuddy", "label": "Mock account", "enabled": True}],
}
MODELS = [{"id": "workbuddy/deepseek-v4.1-flash"},
          {"id": "trae/Doubao-Seed-Code"}, {"id": "zhipu/glm-5.3-flash"}]


class FakeApi:
    base_url = BASE

    def __init__(self):
        self.calls = []
        self.info = build_connection_info(STATE["base_url"], STATE["providers"], STATE["accounts"], MODELS)
        self.defer = False
        self.failure = None
        self.pending = []
        self.posts = []
        self.post_failure = None
        self.login_data = None
        self.key_value = "mock-export-key"
        self.key_failure = None
        self.key_defer = False
        self.key_pending = []

    def post(self, path, callback=None, *, body=None, quiet=False, done=None, error=None, **_):
        self.calls.append(path)
        self.posts.append((path, deepcopy(body), quiet))
        if self.post_failure:
            if error:
                error(self.post_failure)
        elif path.startswith("/ai-gateway/api/login/") and callback:
            callback(deepcopy(self.login_data))
        elif callback:
            callback({"account": {"id": "imported-test"}})
        if done:
            done()

    def call(self, method, path, callback=None, **_):
        self.calls.append(path)
        if callback:
            callback({"ok": True})

    def get(self, path, callback=None, *, done=None, error=None, **_):
        self.calls.append(path)
        if path == "/ai-gateway/api/state":
            value = deepcopy(STATE)
        elif path == "/ai-gateway/api/connection":
            if self.defer:
                self.pending.append((callback, done, error))
                return
            self.complete((callback, done, error))
            return
        elif path == "/ai-gateway/api/key":
            if self.key_defer:
                self.key_pending.append((callback, done, error))
                return
            self.complete_key((callback, done, error))
            return
        else:
            raise AssertionError("Unexpected request: " + path)
        if callback:
            callback(value)
        if done:
            done()

    def complete_key(self, request=None):
        callback, done, error = request or self.key_pending.pop(0)
        if self.key_failure:
            if error:
                error(self.key_failure)
        elif callback:
            callback({"api_key": self.key_value})
        if done:
            done()

    def complete(self, request=None):
        callback, done, error = request or self.pending.pop(0)
        if self.failure:
            if error:
                error(self.failure)
        elif callback:
            callback(deepcopy(self.info))
        if done:
            done()


class GatewayDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = FakeApi()
        self.application.clipboard().setText("clipboard untouched")
        self.page = AIGatewayPage(self.api)
        self.page.refresh()

    def tearDown(self):
        self.application.clipboard().clear()
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def select(self, model):
        index = self.page.model_picker.findData(model)
        self.assertGreaterEqual(index, 0)
        self.page.model_picker.setCurrentIndex(index)

    def test_activation_initializes_key_once_without_copying_or_leaking_it(self):
        self.assertEqual(self.api.calls, ["/ai-gateway/api/state", "/ai-gateway/api/connection",
                                         "/ai-gateway/api/key"])
        self.assertEqual(self.page.models.topLevelItemCount(), 3)
        self.assertEqual(self.page.provider_table.topLevelItemCount(), 4)
        self.assertEqual(self.page.base_url.text(), BASE + "/v1")
        self.assertEqual(self.page.chat_url.text(), BASE + "/v1/chat/completions")
        self.assertEqual(self.page.models_url.text(), BASE + "/v1/models")
        self.assertIn("完整 URL", self.page.client_help.text())
        self.assertTrue(self.page.query_models.isEnabled())
        self.assertNotIn("mock-export-key", self.page.example.toPlainText())
        self.assertTrue(self.page.api_key.isReadOnly())
        self.assertEqual(self.page.api_key.text(), "mock-export-key")
        self.assertEqual(self.page.api_key.echoMode(), QLineEdit.EchoMode.Password)
        self.assertIn("已就绪", self.page.key_status.text())
        self.assertEqual(self.application.clipboard().text(), "clipboard untouched")
        self.assertNotIn("mock-export-key", self.page.key_status.text())
        self.assertNotIn("mock-export-key", self.page.status.text())
        self.page.on_activate()
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 1)

    def test_copy_keeps_platform_prefix_and_example_follows_selected_model(self):
        self.select("trae/Doubao-Seed-Code")
        self.page.copy_model()
        self.assertEqual(self.application.clipboard().text(), "trae/Doubao-Seed-Code")
        self.assertEqual(self.page.model_id.text(), "trae/Doubao-Seed-Code")
        self.assertFalse(self.page.messages_url.isEnabled())
        self.assertIn("system", self.page.model_note.text())
        self.assertIn("Agent", self.page.model_note.text())
        self.page.copy_request_json()
        body = json.loads(self.application.clipboard().text())
        self.assertEqual(body["model"], "trae/Doubao-Seed-Code")
        self.assertEqual(set(body), {"model", "messages", "stream"})
        self.assertEqual(len(body["messages"]), 1)
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 1)

    def test_search_and_provider_filter_intersect_and_selection_updates_setup(self):
        self.page.model_search.setText("deepseek")
        shown = [self.page.models.topLevelItem(i) for i in range(3)
                 if not self.page.models.topLevelItem(i).isHidden()]
        self.assertEqual([item.text(0) for item in shown], ["workbuddy/deepseek-v4.1-flash"])
        self.page.model_platform.setCurrentIndex(self.page.model_platform.findData("trae"))
        self.assertIn("0 / 3", self.page.model_count.text())
        self.page.model_search.clear()
        self.assertIn("1 / 3", self.page.model_count.text())
        self.page.models.setCurrentItem(self.page.models.topLevelItem(1))
        self.assertEqual(self.page.model_id.text(), "trae/Doubao-Seed-Code")

    def test_named_catalog_models_are_searchable_and_keep_full_id_in_requests(self):
        self.api.info["models"][1]["name"] = "豆包专业模型"
        self.page.load_models()
        item = self.page.models.topLevelItem(1)
        self.assertEqual(item.text(1), "豆包专业模型")
        self.page.model_search.setText("豆包专业")
        self.assertFalse(item.isHidden())
        self.assertTrue(self.page.models.topLevelItem(0).isHidden())
        self.page.models.setCurrentItem(item)
        self.assertIn("豆包专业模型", self.page.model_picker.currentText())
        self.assertIn("trae/Doubao-Seed-Code", self.page.model_picker.currentText())
        self.page.copy_request_json()
        self.assertEqual(json.loads(self.application.clipboard().text())["model"], "trae/Doubao-Seed-Code")
        self.page.model_search.setText("trae cn")
        self.assertFalse(item.isHidden())

    def test_doubao_history_support_is_not_labeled_single_user_only(self):
        providers = deepcopy(STATE["providers"]) + [
            {"id": "doubao", "name": "豆包",
             "capabilities": {"chat": True, "tools_supported": False,
                              "api_formats": ["openai-chat-completions"]}}]
        self.api.info = build_connection_info(STATE["base_url"], providers, STATE["accounts"],
                                               MODELS + [{"id": "doubao/doubao", "name": "豆包默认"}])
        self.page.load_models()
        item = self.page.models.topLevelItem(3)
        self.assertEqual(item.text(0), "doubao/doubao")
        self.assertEqual(item.text(2), "豆包")
        self.assertIn("OpenAI", item.text(3))
        self.assertEqual(item.text(4), "纯文本上下文；不适合 Agent")
        self.assertEqual(self.page.models.topLevelItem(1).text(4), "仅单条 user；不适合 Agent")

    def test_copy_guide_explains_full_url_and_does_not_read_or_contain_key(self):
        self.select("workbuddy/deepseek-v4.1-flash")
        self.page.copy_connection_guide()
        guide = self.application.clipboard().text()
        self.assertIn(BASE + "/v1/chat/completions", guide)
        self.assertIn("workbuddy/deepseek-v4.1-flash", guide)
        self.assertIn("完整 URL 关闭", guide)
        self.assertNotIn("mock-export-key", guide)
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 1)

    def test_pending_refresh_clears_stale_model_and_rejects_duplicate_query(self):
        self.api.defer = True
        self.page.load_models()
        count = len(self.api.calls)
        self.page.load_models()
        self.assertEqual(len(self.api.calls), count)
        self.assertEqual(self.page.model_id.text(), "")
        self.assertFalse(self.page.copy_model_button.isEnabled())
        self.assertFalse(self.page.query_models.isEnabled())
        self.api.complete()
        self.assertTrue(self.page.copy_model_button.isEnabled())
        self.assertTrue(self.page.query_models.isEnabled())

    def test_failed_refresh_is_distinct_from_empty_catalog_and_never_uses_stale_model(self):
        self.api.failure = "Not Found"
        self.page.load_models()
        self.assertIn("查询失败", self.page.connection_summary.text())
        self.assertIn("后台服务", self.page.model_note.text())
        self.assertEqual(self.page.model_id.text(), "")
        self.assertFalse(self.page.copy_json_button.isEnabled())
        self.assertTrue(self.page.query_models.isEnabled())

    def test_removed_selection_falls_back_to_server_example_instead_of_first_model(self):
        self.select("zhipu/glm-5.3-flash")
        self.api.info = build_connection_info(STATE["base_url"], STATE["providers"], STATE["accounts"],
                                               [{"id": "trae/Doubao-Seed-Code"}, {"id": "workbuddy/default"}])
        self.page.load_models()
        self.assertEqual(self.page.model_id.text(), "workbuddy/default")

    def test_empty_catalog_explains_account_setup_and_disables_copy(self):
        self.api.info = build_connection_info(STATE["base_url"], STATE["providers"], [], [])
        self.page.load_models()
        self.assertIn("暂无可用模型", self.page.model_count.text())
        self.assertIn("导入", self.page.model_note.text())
        self.assertFalse(self.page.copy_model_button.isEnabled())
        self.assertFalse(self.page.copy_example_button.isEnabled())

    def test_key_is_initialized_then_refetched_for_explicit_copy_or_export(self):
        self.page.copy_key()
        self.assertEqual(self.application.clipboard().text(), "mock-export-key")
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch("app.desktop.ai_gateway_page.QFileDialog.getSaveFileName", return_value=(str(path), "JSON")):
                self.page.export_config()
            config = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(config["base_url"], BASE + "/v1")
        self.assertEqual(config["api_key"], "mock-export-key")
        self.assertEqual(config["models"], [row["id"] for row in MODELS])
        self.assertEqual(config["connection"]["endpoints"]["chat_completions"], BASE + "/v1/chat/completions")
        self.assertNotIn("mock-export-key", json.dumps(config["connection"]))

    def test_failed_export_does_not_fetch_key_or_write_empty_fake_catalog(self):
        self.api.failure = "目录暂不可用"
        with patch("app.desktop.ai_gateway_page.QFileDialog.getSaveFileName") as dialog:
            self.page.export_config()
        dialog.assert_not_called()
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 1)
        self.assertIn("导出失败", self.page.status.text())

    def test_key_visibility_toggles_without_fetching_and_copy_refetches_full_current_key(self):
        self.page.key_toggle.click()
        self.assertEqual(self.page.api_key.echoMode(), QLineEdit.EchoMode.Normal)
        self.assertEqual(self.page.key_toggle.text(), "隐藏")
        self.page.key_toggle.click()
        self.assertEqual(self.page.api_key.echoMode(), QLineEdit.EchoMode.Password)
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 1)
        self.api.key_value = "mpt-fresh_entire-RAW_key-1234567890"
        self.page.key_copy.click()
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 2)
        self.assertEqual(self.page.api_key.text(), self.api.key_value)
        self.assertEqual(self.application.clipboard().text(), self.api.key_value)
        self.assertEqual(self.page.api_key.echoMode(), QLineEdit.EchoMode.Password)
        for text in (self.page.status.text(), self.page.key_status.text(),
                     self.page.example.toPlainText(), self.page.client_help.text()):
            self.assertNotIn(self.api.key_value, text)

    def test_initial_key_failure_is_sanitized_and_retry_does_not_copy(self):
        self.page.close()
        self.page.deleteLater()
        self.api = FakeApi()
        self.api.key_failure = "server echoed mock-export-key"
        self.page = AIGatewayPage(self.api)
        self.page.refresh()
        self.assertEqual(self.page.api_key.text(), "")
        self.assertIn("读取失败", self.page.key_status.text())
        self.assertNotIn("mock-export-key", self.page.key_status.text())
        self.assertFalse(self.page.key_toggle.isEnabled())
        self.assertTrue(self.page.key_retry.isEnabled())
        self.assertEqual(self.application.clipboard().text(), "clipboard untouched")
        self.api.key_failure = None
        self.page.key_retry.click()
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 2)
        self.assertEqual(self.page.api_key.text(), "mock-export-key")
        self.assertIn("已就绪", self.page.key_status.text())
        self.assertEqual(self.application.clipboard().text(), "clipboard untouched")

    def test_key_requests_deduplicate_and_stale_callbacks_cannot_override_new_request(self):
        self.api.key_defer = True
        self.page.load_key()
        old_loaded, old_done, old_failed = self.api.key_pending[0]
        self.page.refresh()
        self.page.load_key()
        self.page.copy_key()
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 2)
        self.assertEqual(len(self.api.key_pending), 1)
        self.assertTrue(self.page.key_loading)
        self.assertFalse(self.page.key_retry.isEnabled())
        self.assertEqual(self.application.clipboard().text(), "clipboard untouched")
        self.api.key_value = "mpt-after-external-rotation"
        self.api.complete_key()
        self.assertEqual(self.application.clipboard().text(), self.api.key_value)
        self.page.load_key()
        old_loaded({"api_key": "mpt-stale-response"})
        old_failed("stale failure with private data")
        old_done()
        self.assertTrue(self.page.key_loading)
        self.assertEqual(self.page.api_key.text(), "")
        self.assertNotIn("stale", self.page.key_status.text())
        self.api.key_value = "mpt-newest-response"
        self.api.complete_key()
        self.assertFalse(self.page.key_loading)
        self.assertEqual(self.page.api_key.text(), self.api.key_value)
        old_loaded({"api_key": "mpt-stale-response"})
        self.assertEqual(self.page.api_key.text(), "mpt-newest-response")
        self.assertEqual(self.application.clipboard().text(), "mpt-after-external-rotation")

    def test_model_refresh_guides_and_examples_do_not_refetch_initialized_key(self):
        self.page.load_models()
        self.page.copy_connection_guide()
        self.page.copy_request_json()
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 1)
        self.page.refresh()
        self.assertEqual(self.api.calls.count("/ai-gateway/api/key"), 2)
        self.assertEqual(self.page.api_key.text(), "mock-export-key")

    def test_invalid_key_response_never_enters_field_or_clipboard(self):
        self.api.key_value = "invalid key with spaces"
        self.page.copy_key()
        self.assertEqual(self.page.api_key.text(), "")
        self.assertIn("读取失败", self.page.key_status.text())
        self.assertEqual(self.application.clipboard().text(), "clipboard untouched")
        self.assertTrue(self.page.key_retry.isEnabled())

    def test_qr_login_shows_provider_hint_and_other_platforms_keep_default(self):
        self.page.providers["qoder"]["capabilities"]["login"] = True
        self.page.platform.setCurrentIndex(self.page.platform.findData("qoder"))
        image = io.BytesIO()
        qrcode.make("https://yun.139.com/w/#/qrcLogin?sID=test").save(image, format="PNG")
        image_data = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()
        hint = "请使用中国移动云盘 App 或微信扫码，并在手机上确认登录。"
        for extra, expected in (({"login_hint": hint}, hint),
                                ({}, "用手机扫描后按平台提示完成授权。每次授权添加一个账号。")):
            with self.subTest(extra=extra):
                self.api.login_data = {"id": "login-test", "auth_url": "https://yun.139.com/",
                                       "qr_data": image_data, **extra}
                self.page.start_login()
                dialog = self.page.dialogs[-1]
                self.assertEqual(dialog.hint.text(), expected)
                self.assertIn("有效期内", dialog.status.text())
                self.assertTrue(dialog.timer.isActive())
                dialog.reject()
                self.assertTrue(dialog.closed)
                self.assertFalse(dialog.timer.isActive())
                self.assertEqual(self.api.calls[-1], "/ai-gateway/api/login/login-test")

    def credential_dialog(self):
        self.page.providers["qoder"]["capabilities"]["credential_import"] = True
        self.page.platform.setCurrentIndex(self.page.platform.findData("qoder"))
        self.page.import_credentials()
        return self.page.dialogs[-1]

    def test_credential_import_uses_capability_and_masks_authorization(self):
        self.assertTrue(self.page.credentials.isHidden())
        self.assertFalse(self.page.credentials.isEnabled())
        dialog = self.credential_dialog()
        self.assertFalse(self.page.credentials.isHidden())
        self.assertTrue(self.page.credentials.isEnabled())
        self.assertEqual(dialog.authorization.echoMode(), QLineEdit.EchoMode.Password)
        dialog.authorization.setText("Basic private-test-authorization")
        dialog.user_id.setText(" test-user " )
        dialog.import_credential()
        self.assertEqual(self.api.posts, [("/ai-gateway/api/credentials/qoder",
            {"authorization": "Basic private-test-authorization", "user_id": "test-user"}, True)])
        self.assertEqual(self.api.calls[-3:], ["/ai-gateway/api/state", "/ai-gateway/api/connection",
                                              "/ai-gateway/api/key"])
        self.assertTrue(dialog.closed)
        self.assertEqual(dialog.authorization.text(), "")
        self.assertEqual(dialog.user_id.text(), "")

    def test_credential_config_only_submits_authorization_fields(self):
        dialog = self.credential_dialog()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"authorization": "Basic config-secret", "userId": "config-user",
                "account": "account-value", "realToken": "token-value",
                "baseUrl": "https://untrusted.invalid", "apiKey": "unrelated-secret",
                "extra": {"unexpected": True}}), encoding="utf-8")
            with patch("app.desktop.ai_gateway_page.QFileDialog.getOpenFileName", return_value=(str(path), "JSON")):
                dialog.load_config()
        self.assertEqual(set(dialog.config_credential), {"authorization", "user_id", "account", "realToken"})
        dialog.import_credential()
        body = self.api.posts[-1][1]
        self.assertEqual(set(body), {"authorization", "user_id", "account", "realToken"})
        self.assertEqual(body["user_id"], "config-user")
        self.assertNotIn("unrelated-secret", json.dumps(body))
        self.assertEqual(dialog.config_credential, {})

    def test_credential_cancel_clears_inputs_and_invalid_config_does_not_disclose_data(self):
        dialog = self.credential_dialog()
        dialog.authorization.setText("Basic cancel-secret")
        dialog.config_credential = {"realToken": "config-secret"}
        dialog.reject()
        self.assertEqual(dialog.authorization.text(), "")
        self.assertEqual(dialog.config_credential, {})
        self.assertEqual(self.api.posts, [])
        dialog = self.credential_dialog()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"authorization": "Basic broken-secret', encoding="utf-8")
            with patch("app.desktop.ai_gateway_page.QFileDialog.getOpenFileName", return_value=(str(path), "JSON")):
                dialog.load_config()
        self.assertIn("配置文件无效", dialog.status.text())
        self.assertNotIn("broken-secret", dialog.status.text())
        dialog.reject()

    def test_clearing_loaded_fields_does_not_reuse_config_authorization_or_user_id(self):
        dialog = self.credential_dialog()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"authorization": "Basic old-authorization",
                "userId": "old-user", "account": "fallback-account",
                "realToken": "fallback-token"}), encoding="utf-8-sig")
            with patch("app.desktop.ai_gateway_page.QFileDialog.getOpenFileName", return_value=(str(path), "JSON")):
                dialog.load_config()
        self.assertEqual(dialog.authorization.text(), "Basic old-authorization")
        dialog.authorization.clear()
        dialog.user_id.clear()
        dialog.import_credential()
        self.assertEqual(self.api.posts[-1][1], {"account": "fallback-account",
                                                "realToken": "fallback-token"})

    def test_cleared_config_authorization_without_account_fallback_requires_input(self):
        dialog = self.credential_dialog()
        dialog.config_credential = {"authorization": "Basic old-authorization", "user_id": "old-user"}
        dialog.import_credential()
        self.assertEqual(self.api.posts, [])
        self.assertIn("请粘贴完整 Basic", dialog.status.text())
        dialog.reject()

    def test_credential_failure_suppresses_server_input_and_allows_retry(self):
        dialog = self.credential_dialog()
        dialog.import_credential()
        self.assertEqual(self.api.posts, [])
        self.api.post_failure = "server echoed Basic input-secret"
        dialog.authorization.setText("Basic input-secret")
        dialog.import_credential()
        self.assertIn("凭据导入失败", dialog.status.text())
        self.assertNotIn("input-secret", dialog.status.text())
        self.assertEqual(dialog.authorization.text(), "")
        self.assertTrue(dialog.submit.isEnabled())
        dialog.reject()


if __name__ == "__main__":
    unittest.main()
