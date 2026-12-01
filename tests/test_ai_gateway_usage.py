import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway
from modules.ai_gateway.store import AccountStore
from modules.ai_gateway.usage import MAX_COUNT, SHANGHAI, UsageCapture, UsageStore, normalize_usage
from test_ai_gateway_core import FakeProvider, MemoryStore


NOW = datetime(2026, 12, 1, 0, 30, tzinfo=SHANGHAI)


def counts(prompt=100, output=20, cached=30, creation=10, reasoning=5):
    return dict(input_tokens=prompt, output_tokens=output, total_tokens=prompt + output,
                cache_read_tokens=cached, cache_creation_tokens=creation, reasoning_tokens=reasoning)


class UsageNormalizationTests(unittest.TestCase):
    def test_openai_cache_and_reasoning_are_subsets_not_added_twice(self):
        actual = normalize_usage({"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 999,
            "prompt_tokens_details": {"cached_tokens": 30, "cache_creation_tokens": 10},
            "completion_tokens_details": {"reasoning_tokens": 5}})
        self.assertEqual(actual, counts())

    def test_anthropic_cache_is_added_to_exclusive_input(self):
        actual = normalize_usage({"input_tokens": 60, "output_tokens": 20,
                                 "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10})
        self.assertEqual(actual, counts(reasoning=0))

    def test_anthropic_creation_ttl_breakdown_is_not_added_twice(self):
        actual = normalize_usage({"input_tokens": 60, "output_tokens": 20, "cache_read_input_tokens": 30,
                                 "cache_creation_input_tokens": 10,
                                 "cache_creation": {"ephemeral_5m_input_tokens": 4, "ephemeral_1h_input_tokens": 6}})
        self.assertEqual(actual, counts(reasoning=0))

    def test_responses_input_with_nested_cache_already_includes_cache(self):
        self.assertEqual(normalize_usage({"input_tokens": 100, "output_tokens": 20,
            "input_tokens_details": {"cached_tokens": 30}, "output_tokens_details": {"reasoning_tokens": 5}}),
            counts(creation=0))

    def test_missing_invalid_and_inconsistent_usage_is_not_measured(self):
        for value in (None, {}, {"total_tokens": 120}, {"prompt_tokens": 100},
                      {"prompt_tokens": True, "completion_tokens": 20},
                      {"prompt_tokens": -1, "completion_tokens": 20},
                      {"prompt_tokens": 100, "completion_tokens": 2.5},
                      {"prompt_tokens": 100, "completion_tokens": 20, "cache_read_input_tokens": -1},
                      {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": True},
                      {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": "5"}},
                      {"prompt_tokens": 10, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 11}},
                      {"prompt_tokens": 100, "completion_tokens": 20, "reasoning_tokens": 21}):
            with self.subTest(value=value):
                self.assertIsNone(normalize_usage(value))

    def test_zero_usage_is_a_measurement(self):
        value = normalize_usage({"prompt_tokens": 0, "completion_tokens": 0})
        self.assertIsNotNone(value)
        self.assertEqual(value["total_tokens"], 0)

    def test_implausibly_large_upstream_counts_are_not_trusted(self):
        self.assertIsNone(normalize_usage({"prompt_tokens": 2**62 - 1, "completion_tokens": 0}))
        self.assertIsNone(normalize_usage({"prompt_tokens": MAX_COUNT, "completion_tokens": 1}))
        self.assertIsNotNone(normalize_usage({"prompt_tokens": MAX_COUNT, "completion_tokens": 0}))

    def test_cumulative_usage_chunks_are_merged_without_summing(self):
        capture = UsageCapture({"messages": [{"role": "user", "content": "private"}]})
        capture.started_upstream = True
        for value in ({"input_tokens": 60, "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10},
                      {"output_tokens": 10}, {"output_tokens": 20}, {"output_tokens": None}):
            capture.add({"usage": value})
        self.assertEqual(capture.result(), {"usage_source": "upstream", **counts(reasoning=0)})

    def test_text_only_estimate_is_explicit_and_does_not_retain_content(self):
        capture = UsageCapture({"messages": [{"role": "user", "content": "你好abcd"}]})
        capture.started_upstream = True
        capture.add({"choices": [{"delta": {"content": "测试"}}]})
        value = capture.result()
        self.assertEqual((value["usage_source"], value["input_tokens"], value["output_tokens"]), ("estimated", 3, 2))
        self.assertNotIn("你好", repr(vars(capture)))
        self.assertNotIn("测试", repr(vars(capture)))
        capture.add({"usage": {"private_upstream_field": "secret-usage-content"}})
        self.assertNotIn("secret-usage-content", repr(vars(capture)))

    def test_tools_and_images_without_usage_stay_unknown(self):
        for payload in ({"messages": [{"role": "user", "content": "hello"}], "tools": [{"type": "function"}]},
                        {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]},
                        {"messages": [{"role": "tool", "content": "hello"}]}):
            with self.subTest(payload=payload):
                capture = UsageCapture(payload)
                capture.started_upstream = True
                self.assertEqual(capture.result()["usage_source"], "unknown")
        capture = UsageCapture({"messages": [{"role": "user", "content": "hello"}]})
        capture.started_upstream = True
        capture.add({"choices": [{"delta": {"tool_calls": [{"id": "private"}]}}]})
        self.assertEqual(capture.result()["usage_source"], "unknown")


class UsageStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = UsageStore()
        self.addCleanup(self.store.close)
        self.clock = patch("modules.ai_gateway.usage.time.time", return_value=NOW.timestamp())
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def record(self, **kwargs):
        value = dict(started_at=NOW.timestamp() - 1, duration_ms=1000, provider="fake", model="fake/text",
                     status="success", usage_source="upstream", **counts())
        value.update(kwargs)
        return self.store.record(**value)

    def test_empty_summary_has_full_metrics_zero_filled_trend_and_unknown_cost(self):
        value = self.store.summary()
        self.assertEqual(value["timezone"], "Asia/Shanghai")
        self.assertEqual(value["period"]["requests"], 0)
        self.assertIsNone(value["period"]["cost_usd"])
        self.assertEqual(len(value["trend"]), 7)
        self.assertEqual(value["trend"][0]["bucket"], "2026-11-25")
        self.assertEqual(value["recent"], [])
        self.assertEqual(value["by_model"], [])

    def test_shanghai_midnight_period_lifetime_and_rolling_minute(self):
        self.record(started_at=NOW - timedelta(days=20))
        self.record(started_at="2026-11-30T23:59:59+08:00")
        self.record(started_at="2026-12-01T00:00:00+08:00")
        self.record(started_at=NOW.timestamp() - 30)
        self.record(started_at=NOW.timestamp() + 60)
        actual = self.store.summary()
        self.assertEqual(actual["lifetime"]["requests"], 4)
        self.assertEqual(actual["period"]["requests"], 3)
        self.assertEqual(actual["today"]["requests"], 2)
        self.assertEqual(actual["rpm"], 1)
        self.assertEqual(actual["tpm"], 120)
        self.assertEqual(actual["trend"][-2]["requests"], 1)
        self.assertEqual(actual["trend"][-1]["requests"], 2)
        self.assertTrue(actual["recent"][0]["started_at"].endswith("+08:00"))

    def test_hourly_buckets_include_empty_hours_and_keep_shanghai_offset(self):
        self.record(started_at="2026-11-30T23:59:59+08:00")
        self.record()
        value = self.store.summary(days=7, granularity="hour")
        self.assertLessEqual(len(value["trend"]), 168)
        self.assertEqual(value["trend"][-1]["bucket"], "2026-12-01T00:00:00+08:00")
        self.assertEqual(value["trend"][-2]["requests"], 1)
        self.assertEqual(value["trend"][0]["requests"], 0)

    def test_provider_and_model_filters_apply_to_every_section(self):
        self.record()
        self.record(model="fake/other")
        self.record(provider="another", model="another/text")
        value = self.store.summary(provider="fake", model="fake/other")
        self.assertEqual(value["lifetime"]["requests"], 1)
        self.assertEqual(value["today"]["requests"], 1)
        self.assertEqual(value["rpm"], 1)
        self.assertEqual([row["model"] for row in value["by_model"]], ["fake/other"])
        self.assertEqual([row["provider"] for row in value["by_provider"]], ["fake"])
        self.assertEqual([row["model"] for row in value["recent"]], ["fake/other"])

    def test_status_source_average_and_cache_hit_rate(self):
        self.record(duration_ms=1000)
        self.record(status="failed", usage_source="estimated", duration_ms=2000)
        self.record(status="cancelled", usage_source="unknown", duration_ms=3000, **dict.fromkeys(counts(), 0))
        period = self.store.summary()["period"]
        for name in ("successful_requests", "failed_requests", "cancelled_requests", "measured_requests",
                     "estimated_requests", "unknown_requests"):
            self.assertEqual(period[name], 1)
        self.assertEqual(period["avg_duration_ms"], 2000)
        self.assertEqual(period["total_tokens"], 240)
        self.assertEqual(period["cache_hit_rate"], 0.3)
        self.assertEqual(period["unpriced_requests"], 3)

    def test_reference_price_counts_cache_and_reasoning_once_and_keeps_snapshot(self):
        self.store.set_pricing("fake/text", input=2, output=10, cache_read=0.2, cache_creation=3)
        snapshot = self.store.price_snapshot("fake/text")
        self.store.set_pricing("fake/text", input=200, output=1000, cache_read=20, cache_creation=300)
        self.record(pricing_snapshot=snapshot)
        cost = (60 * 2 + 20 * 10 + 30 * 0.2 + 10 * 3) / 1_000_000
        self.assertAlmostEqual(self.store.summary()["period"]["cost_usd"], cost)
        self.store.set_pricing("fake/text", input=1, output=1, cache_read=1, cache_creation=1)
        self.assertAlmostEqual(self.store.summary()["period"]["cost_usd"], cost)

    def test_missing_required_cache_rate_keeps_total_unknown(self):
        self.store.set_pricing("fake/text", input=2, output=10)
        self.record()
        period = self.store.summary()["period"]
        self.assertIsNone(period["cost_usd"])
        self.assertEqual(period["unpriced_requests"], 1)
        self.record(cache_read_tokens=0, cache_creation_tokens=0)
        period = self.store.summary()["period"]
        self.assertIsNone(period["cost_usd"])
        self.assertEqual((period["priced_requests"], period["unpriced_requests"]), (1, 1))

    def test_no_configured_prices_at_request_start_stays_unknown_after_config_change(self):
        self.store.set_pricing("fake/text", input=1, output=1, cache_read=1, cache_creation=1)
        self.record(pricing_snapshot=None)
        self.assertIsNone(self.store.summary()["recent"][0]["cost_usd"])

    def test_price_validation_rejects_boolean_negative_nonfinite_and_bad_model(self):
        for value in (True, -1, float("nan"), float("inf"), "1", 10**500):
            with self.subTest(value=str(value)[:20]), self.assertRaises(GatewayError):
                self.store.set_pricing("fake/text", input=value)
        for model in ("text", "/text", "fake/", "fake/ \n", None, " fake/text"):
            with self.subTest(model=model), self.assertRaises(GatewayError):
                self.store.set_pricing(model, input=1)
        self.assertEqual(self.store.pricing()["models"], [])

    def test_zero_prices_and_nullable_fields_round_trip(self):
        actual = self.store.set_pricing("fake/text", input=0, output=0)
        self.assertEqual(actual["currency"], "USD")
        self.assertEqual(actual["unit"], "per_million_tokens")
        self.assertEqual(actual["models"], [{"model": "fake/text", "input": 0, "output": 0,
                                            "cache_read": None, "cache_creation": None}])
        self.record(cache_read_tokens=0, cache_creation_tokens=0)
        self.assertEqual(self.store.summary()["period"]["cost_usd"], 0)

    def test_range_and_filter_validation(self):
        for kwargs in ({"days": True}, {"days": 0}, {"days": 91}, {"days": "7"},
                       {"granularity": "month"}, {"provider": "bad/platform"}, {"model": "bare"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(GatewayError):
                self.store.summary(**kwargs)

    def test_recent_is_limited_and_duplicates_are_idempotent(self):
        for number in range(25):
            self.record(started_at=NOW.timestamp() - 100 + number, id=str(number))
        self.record(id="24")
        value = self.store.summary()
        self.assertEqual(value["period"]["requests"], 25)
        self.assertEqual(len(value["recent"]), 20)
        self.assertEqual(value["recent"][0]["id"], "24")

    def test_parallel_records_are_not_lost(self):
        with ThreadPoolExecutor(max_workers=8) as workers:
            list(workers.map(lambda number: self.record(id=str(number)), range(80)))
        self.assertEqual(self.store.summary()["lifetime"]["requests"], 80)

    def test_extreme_counters_cannot_poison_later_aggregations(self):
        for _ in range(5):
            with self.assertRaises(ValueError):
                self.record(input_tokens=2**62 - 1, output_tokens=0, total_tokens=2**62 - 1,
                            cache_read_tokens=0, cache_creation_tokens=0, reasoning_tokens=0)
        for _ in range(5):
            self.record(input_tokens=MAX_COUNT, output_tokens=0, total_tokens=MAX_COUNT,
                        cache_read_tokens=0, cache_creation_tokens=0, reasoning_tokens=0)
        value = self.store.summary()
        self.assertEqual(value["lifetime"]["total_tokens"], MAX_COUNT * 5)
        self.assertEqual(value["lifetime"]["requests"], 5)

    def test_persistent_records_and_rates_survive_reopen_without_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.sqlite3"
            persistent = UsageStore(path)
            self.assertFalse(path.exists())
            persistent.set_pricing("fake/text", input=1, output=1)
            persistent.record(started_at=NOW, duration_ms=20, provider="fake", model="fake/text", account_id="opaque-id",
                              usage_source="upstream", input_tokens=2, output_tokens=1, total_tokens=3)
            persistent.close()
            restored = UsageStore(path)
            try:
                self.assertEqual(restored.summary()["lifetime"]["total_tokens"], 3)
                self.assertEqual(restored.pricing()["models"][0]["input"], 1)
                database = sqlite3.connect(path)
                try:
                    columns = [row[1] for row in database.execute("PRAGMA table_info(requests)")]
                finally:
                    database.close()
                self.assertNotIn("messages", columns)
                self.assertNotIn("credential", columns)
                self.assertNotIn("content", columns)
            finally:
                restored.close()


class GatewayUsageIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.accounts = MemoryStore()
        self.account = self.accounts.upsert("fake", {"token": "secret-credential"}, "user")
        self.provider = FakeProvider()
        self.usage = UsageStore()
        self.addCleanup(self.usage.close)
        self.gateway = Gateway(store=self.accounts, providers={"fake": self.provider}, usage=self.usage)
        self.payload = {"model": "fake/text", "messages": [{"role": "user", "content": "secret-prompt"}]}

    def row(self):
        rows = self.usage.summary()["recent"]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_complete_request_saves_one_measured_record_without_content(self):
        chunks = list(self.gateway.chat(self.payload))
        self.assertEqual(chunks[-1]["usage"]["total_tokens"], 5)
        row = self.row()
        self.assertEqual((row["status"], row["usage_source"], row["total_tokens"]), ("success", "upstream", 5))
        self.assertEqual(row["account_id"], self.account["id"])
        self.assertGreaterEqual(row["duration_ms"], 0)
        public = json.dumps(self.usage.summary())
        for secret in ("secret-prompt", "secret-credential", "hello"):
            self.assertNotIn(secret, public)

    def test_repeated_upstream_usage_is_not_counted_twice(self):
        self.provider.frames.append(self.provider.frames[-1])
        list(self.gateway.chat(self.payload))
        self.assertEqual(self.row()["total_tokens"], 5)

    def test_close_and_double_close_record_exactly_one_cancellation(self):
        stream = self.gateway.chat(self.payload)
        next(stream)
        stream.close()
        stream.close()
        row = self.row()
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["usage_source"], "estimated")
        self.assertEqual(self.provider.closed, 1)

    def test_failure_after_usage_preserves_measured_counts(self):
        self.provider.frames.append(GatewayError("private upstream failure", 502))
        with self.assertRaises(GatewayError):
            list(self.gateway.chat(self.payload))
        self.assertEqual((self.row()["status"], self.row()["usage_source"]), ("failed", "upstream"))
        self.assertEqual(self.row()["total_tokens"], 5)

    def test_incomplete_stream_is_recorded_as_failure_with_estimated_counts(self):
        self.provider.frames = self.provider.frames[:1]
        with self.assertRaises(GatewayError):
            list(self.gateway.chat(self.payload))
        self.assertEqual((self.row()["status"], self.row()["usage_source"]), ("failed", "estimated"))

    def test_invalid_request_records_failure_without_estimating_or_leaking_model_input(self):
        self.payload["model"] = "secret-invalid-model"
        with self.assertRaises(GatewayError):
            list(self.gateway.chat(self.payload))
        row = self.row()
        self.assertEqual((row["status"], row["usage_source"], row["model"]), ("failed", "unknown", "unknown/unknown"))
        self.assertIsNone(row["account_id"])
        self.assertEqual(row["total_tokens"], 0)

    def test_upstream_without_usage_estimates_text_but_tools_remain_unknown(self):
        self.provider.frames = self.provider.frames[:2]
        list(self.gateway.chat(self.payload))
        self.assertEqual(self.row()["usage_source"], "estimated")
        other = UsageStore()
        self.addCleanup(other.close)
        self.gateway.usage = other
        self.payload["tools"] = [{"type": "function"}]
        list(self.gateway.chat(self.payload))
        self.assertEqual(other.summary()["recent"][0]["usage_source"], "unknown")

    def test_price_is_snapshotted_at_request_start(self):
        self.usage.set_pricing("fake/text", input=2, output=10)
        stream = self.gateway.chat(self.payload)
        next(stream)
        self.usage.set_pricing("fake/text", input=200, output=1000)
        list(stream)
        self.assertAlmostEqual(self.row()["cost_usd"], (3 * 2 + 2 * 10) / 1_000_000)

    def test_statistics_failure_does_not_break_response_or_log_secrets(self):
        broken = Mock()
        broken.price_snapshot.return_value = None
        broken.record.side_effect = OSError("secret-credential secret-prompt")
        self.gateway.usage = broken
        with self.assertLogs("modules.ai_gateway.core", level="WARNING") as logs:
            chunks = list(self.gateway.chat(self.payload))
        self.assertEqual(chunks[-1]["usage"]["total_tokens"], 5)
        self.assertEqual(broken.record.call_count, 1)
        self.assertNotIn("secret", " ".join(logs.output))

    def test_default_test_store_is_memory_and_real_account_store_is_lazy_local_file(self):
        memory = Gateway(store=self.accounts, providers={})
        self.addCleanup(memory.usage.close)
        self.assertIsNone(memory.usage.path)
        with tempfile.TemporaryDirectory() as directory:
            account_path = Path(directory) / "accounts.json"
            real = Gateway(store=AccountStore(account_path), providers={})
            self.assertEqual(real.usage.path, account_path.parent / "usage.sqlite3")
            self.assertFalse(real.usage.path.exists())
            real.usage.close()

    def test_real_http_routes_record_each_stream_and_nonstream_request_once(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from modules.ai_gateway import routes

        app = FastAPI()
        app.add_exception_handler(GatewayError, routes.error_response)
        app.include_router(routes.proxy_router)
        headers = {"Authorization": "Bearer " + self.accounts.key}
        with patch.object(routes, "GATEWAY", self.gateway), TestClient(app) as client:
            for path, payload in (("/v1/chat/completions", {**self.payload, "stream": False}),
                                  ("/v1/chat/completions", {**self.payload, "stream": True}),
                                  ("/v1/messages", {**self.payload, "max_tokens": 128, "stream": False}),
                                  ("/v1/messages", {**self.payload, "max_tokens": 128, "stream": True})):
                with self.subTest(path=path, stream=payload["stream"]):
                    before = self.usage.summary()["lifetime"]["requests"]
                    response = client.post(path, headers=headers, json=payload)
                    self.assertEqual(response.status_code, 200)
                    actual = self.usage.summary()["lifetime"]
                    self.assertEqual(actual["requests"], before + 1)
                    self.assertEqual(actual["total_tokens"], 5 * (before + 1))


if __name__ == "__main__":
    unittest.main()
