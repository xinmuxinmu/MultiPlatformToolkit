"""Preserve cache accounting across native Anthropic and OpenAI transport events."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.providers.qwen_maas import _anthropic_chunks


class QwenUsageTransportTests(unittest.TestCase):
    def chunks(self, initial=None, final=None):
        start = {"type": "message_start", "message": {"id": "sample"}}
        if initial is not None:
            start["message"]["usage"] = initial
        end = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
        if final is not None:
            end["usage"] = final
        values = [start, {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "OK"}},
                  end, {"type": "message_stop"}]
        return list(_anthropic_chunks(((value["type"], json.dumps(value)) for value in values), "model"))

    def test_native_cache_is_included_once_in_openai_prompt_and_details(self):
        chunks = self.chunks({"input_tokens": 60, "output_tokens": 0,
                              "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10,
                              "private_extra": "not-exported"}, {"output_tokens": 20})
        self.assertEqual(chunks[-1]["usage"], {"prompt_tokens": 100, "completion_tokens": 20,
            "total_tokens": 120, "prompt_tokens_details": {"cached_tokens": 30, "cache_creation_tokens": 10}})
        self.assertNotIn("not-exported", json.dumps(chunks))

    def test_missing_counts_never_become_false_zero_measurements(self):
        for initial, final in ((None, None), ({"input_tokens": 60}, None),
                               ({"input_tokens": 60, "output_tokens": 0}, None),
                               (None, {"output_tokens": 20}),
                               ({"output_tokens": 0}, {"output_tokens": 20})):
            with self.subTest(initial=initial, final=final):
                self.assertFalse(any("usage" in chunk for chunk in self.chunks(initial, final)))

    def test_explicit_terminal_zero_usage_remains_valid(self):
        chunks = self.chunks({"input_tokens": 0, "output_tokens": 0}, {"output_tokens": 0})
        self.assertEqual(chunks[-1]["usage"], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})

    def test_invalid_known_counters_fail_without_echoing_private_values(self):
        for bad in (-1, True, "private-invalid-count", 1.5):
            with self.subTest(bad=bad), self.assertRaises(GatewayError) as caught:
                self.chunks({"input_tokens": 60}, {"output_tokens": bad})
            self.assertEqual(caught.exception.code, "invalid_stream")
            self.assertNotIn("private-invalid-count", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
