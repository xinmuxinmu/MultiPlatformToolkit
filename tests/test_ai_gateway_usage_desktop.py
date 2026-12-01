"""Exercise the native usage dashboard without HTTP or platform credentials."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from app.desktop.ai_gateway_page import AIGatewayPage
from app.desktop.ai_gateway_usage import TokenTrend
from test_ai_gateway_desktop import FakeApi


METRICS = dict(requests=3, successful_requests=1, failed_requests=1, cancelled_requests=1,
    input_tokens=1000, output_tokens=100, total_tokens=1100, cache_read_tokens=600,
    cache_creation_tokens=100, reasoning_tokens=25, measured_requests=1, estimated_requests=1,
    unknown_requests=1, cost_usd=None, priced_requests=0, unpriced_requests=3,
    avg_duration_ms=2500, cache_hit_rate=0.6)


def usage_data():
    return dict(timezone="Asia/Shanghai", days=7, granularity="day", today=deepcopy(METRICS),
        lifetime={**METRICS, "total_tokens": 2_000_000, "requests": 5000}, period=deepcopy(METRICS),
        rpm=2, tpm=400, by_provider=[dict(provider="fake", **METRICS)],
        by_model=[dict(provider="fake", model="fake/text", **METRICS)],
        trend=[dict(bucket="2026-12-01", **METRICS)], recent=[dict(id="test-id",
            started_at="2026-12-01T01:02:03Z", provider="fake", model="fake/text",
            status="success", usage_source=source, duration_ms=2500, input_tokens=1000,
            output_tokens=100, total_tokens=1100, cache_read_tokens=600,
            cache_creation_tokens=100, reasoning_tokens=25, cost_usd=None)
            for source in ("upstream", "estimated", "unknown")])


class UsageApi(FakeApi):
    def __init__(self):
        super().__init__()
        self.usage = usage_data()
        self.usage_pending = []
        self.usage_defer = False
        self.usage_failure = None
        self.usage_params = []
        self.prices = []
        self.price_saves = []

    def get(self, path, callback=None, *, params=None, done=None, error=None, **kwargs):
        if path == "/ai-gateway/api/usage":
            self.calls.append(path)
            self.usage_params.append(deepcopy(params))
            request = (callback, done, error)
            if self.usage_defer:
                self.usage_pending.append(request)
            else:
                self.complete_usage(request)
        elif path == "/ai-gateway/api/usage/pricing":
            self.calls.append(path)
            callback(dict(currency="USD", unit="per_million_tokens", models=deepcopy(self.prices)))
            if done:
                done()
        else:
            super().get(path, callback, done=done, error=error, **kwargs)

    def complete_usage(self, request=None):
        callback, done, error = request or self.usage_pending.pop(0)
        if self.usage_failure:
            if error:
                error(self.usage_failure)
        elif callback:
            callback(deepcopy(self.usage))
        if done:
            done()

    def call(self, method, path, callback=None, *, body=None, done=None, **kwargs):
        if path == "/ai-gateway/api/usage/pricing" and method == "PUT":
            self.price_saves.append(deepcopy(body))
            self.prices = [deepcopy(body)]
            if callback:
                callback(dict(currency="USD", unit="per_million_tokens", models=deepcopy(self.prices)))
            if done:
                done()
        else:
            super().call(method, path, callback, body=body, **kwargs)


class GatewayUsageDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = UsageApi()
        self.page = AIGatewayPage(self.api)
        self.panel = self.page.usage_panel
        self.page.refresh()

    def tearDown(self):
        if self.panel.pricing_dialog is not None:
            self.panel.pricing_dialog.reject()
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def activate(self):
        self.page.section_tabs.setCurrentIndex(1)

    def test_statistics_load_lazily_and_render_cache_cost_and_source(self):
        self.assertNotIn("/ai-gateway/api/usage", self.api.calls)
        self.activate()
        self.assertEqual(self.api.usage_params, [{"days": 7, "granularity": "day"}])
        self.assertEqual(self.panel.metrics["today_tokens"].value.text(), "1.1K")
        self.assertEqual(self.panel.metrics["lifetime_tokens"].value.text(), "2M")
        self.assertIn("缓存读取 600 / 创建 100", self.panel.metrics["today_tokens"].detail.text())
        self.assertEqual(self.panel.metrics["cache"].value.text(), "60.0%")
        self.assertEqual(self.panel.metrics["cost"].value.text(), "未配置")
        self.assertEqual(self.panel.metrics["latency"].value.text(), "2.50s")
        self.assertEqual(self.panel.providers.topLevelItemCount(), 1)
        self.assertEqual(self.panel.models.topLevelItem(0).text(0), "fake/text")
        self.assertEqual(self.panel.recent.topLevelItem(0).text(0), "12-01 09:02:03")
        self.assertEqual([self.panel.recent.topLevelItem(i).text(3) for i in range(3)],
                         ["上游实测", "本地估算", "未知"])
        self.assertEqual(self.panel.recent.topLevelItem(2).text(4), "—")
        self.assertIn("本地估算 1 次 / 未知 1 次", self.panel.note.text())
        self.assertEqual(TokenTrend.count(METRICS, "input"), 300)

    def test_filter_changes_query_current_range_and_obsolete_callbacks_cannot_replace_it(self):
        self.api.usage_defer = True
        self.activate()
        first = self.api.usage_pending.pop(0)
        self.panel.range.setCurrentIndex(2)
        second = self.api.usage_pending.pop(0)
        self.panel.granularity.setCurrentIndex(1)
        self.assertEqual(self.api.usage_params[-1], {"days": 30, "granularity": "hour"})
        self.api.complete_usage()
        self.assertFalse(self.panel.loading)
        self.assertTrue(self.panel.refresh_button.isEnabled())
        self.api.usage["today"]["total_tokens"] = 999999
        self.api.complete_usage(first)
        self.api.usage_failure = "server private error"
        self.api.complete_usage(second)
        self.assertEqual(self.panel.metrics["today_tokens"].value.text(), "1.1K")
        self.assertNotIn("失败", self.panel.status.text())

    def test_failed_refresh_keeps_previous_result_and_displays_retry_without_raw_error(self):
        self.activate()
        self.api.usage_failure = "private database path and credential"
        self.panel.refresh()
        self.assertIn("统计读取失败", self.panel.status.text())
        self.assertIn("保留上次结果", self.panel.status.text())
        self.assertNotIn("private", self.panel.status.text())
        self.assertEqual(self.panel.metrics["today_tokens"].value.text(), "1.1K")
        self.assertTrue(self.panel.refresh_button.isEnabled())
        self.api.usage_failure = None
        self.panel.refresh()
        self.assertNotIn("失败", self.panel.status.text())

    def test_duplicate_refresh_is_suppressed_while_loading(self):
        self.api.usage_defer = True
        self.activate()
        self.panel.refresh()
        self.panel.refresh()
        self.assertEqual(len(self.api.usage_pending), 1)
        self.assertFalse(self.panel.refresh_button.isEnabled())
        self.api.complete_usage()
        self.assertTrue(self.panel.refresh_button.isEnabled())

    def test_timer_stops_when_tab_or_whole_page_is_hidden(self):
        self.page.resize(1150, 850)
        self.page.show()
        self.activate()
        self.app.processEvents()
        self.assertTrue(self.panel.timer.isActive())
        self.page.section_tabs.setCurrentIndex(0)
        self.assertFalse(self.panel.timer.isActive())
        before = len(self.api.usage_params)
        self.panel.auto_refresh()
        self.assertEqual(len(self.api.usage_params), before)
        self.activate()
        self.assertTrue(self.panel.timer.isActive())
        self.page.hide()
        self.assertFalse(self.panel.timer.isActive())
        self.page.show()
        self.assertTrue(self.panel.timer.isActive())

    def test_empty_state_and_free_configured_cost_are_distinct_from_unconfigured(self):
        self.api.usage = {}
        self.activate()
        self.assertIn("还没有调用记录", self.panel.status.text())
        self.assertEqual(self.panel.metrics["cost"].value.text(), "未配置")
        self.assertEqual(self.panel.recent.topLevelItemCount(), 0)
        self.assertFalse(self.panel.trend.grab().isNull())
        self.api.usage = usage_data()
        self.api.usage["today"]["cost_usd"] = 0
        self.panel.refresh()
        self.assertEqual(self.panel.metrics["cost"].value.text(), "$0.0000")
        self.assertFalse(self.panel.trend.grab().isNull())

    def test_pricing_distinguishes_free_and_missing_values_and_saves_model_id(self):
        self.activate()
        self.panel.edit_pricing()
        dialog = self.panel.pricing_dialog
        dialog.model.setCurrentText("text")
        dialog.save()
        self.assertEqual(self.api.price_saves, [])
        self.assertIn("完整模型 ID", dialog.status.text())
        dialog.model.setCurrentText("fake/text")
        dialog.rates["input"].setValue(0)
        dialog.rates["output"].setValue(2.5)
        dialog.save()
        self.assertEqual(self.api.price_saves, [dict(model="fake/text", input=0, output=2.5,
                                                   cache_read=None, cache_creation=None)])
        self.assertIn("参考单价已保存", dialog.status.text())
        self.assertEqual(len(self.api.usage_params), 2)
        self.panel.edit_pricing()
        self.assertIs(self.panel.pricing_dialog, dialog)


if __name__ == "__main__":
    unittest.main()
