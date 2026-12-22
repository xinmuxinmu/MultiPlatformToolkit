"""Generated synthetic TT-data bodies; no real capture or identity material."""
import gzip
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_log_decode as decoder


TRACK = "11111111"
OTHER_TRACK = "22222222"
PRIVATE = "synthetic-private-do-not-return"
PUBLIC_FORMAT_CONSTANT = bytes((
    77, 212, 194, 230, 184, 49, 98, 9, 14, 82, 179, 199, 166, 115, 59, 164,
    28, 178, 70, 43, 130, 154, 181, 138, 25, 107, 57, 219, 87, 23, 117, 36,
    244, 155, 175, 127, 8, 232, 214, 141, 38, 167, 46, 55, 193, 169, 90, 47,
    31, 5, 165, 24, 146, 174, 242, 148, 151, 50, 182, 42, 56, 170, 221, 88,
))


def synthetic_body(payload=None, *, json_bytes=None, compressed=None, digest=None,
                   plaintext=None, invalid_padding=False):
    """Test-only fixture construction; never contacts an endpoint."""
    if plaintext is None:
        if compressed is None:
            if json_bytes is None:
                data = {"event_v3": []} if payload is None else payload
                json_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            compressed = gzip.compress(json_bytes, mtime=0)
        plaintext = (hashlib.sha512(compressed).digest() if digest is None else digest) + compressed
    pad = 16 - len(plaintext) % 16
    padded = plaintext + bytes((pad,)) * pad
    if invalid_padding == "prefix":
        padded = padded[:-2] + bytes((padded[-2] ^ 1, padded[-1]))
    elif invalid_padding:
        padded = padded[:-1] + bytes((0,))
    seed = bytes(range(32))
    material = hashlib.sha512(hashlib.sha512(seed).digest() + PUBLIC_FORMAT_CONSTANT).digest()
    encryptor = Cipher(algorithms.AES(material[:16]), modes.CBC(material[16:32])).encryptor()
    return bytes((116, 99, 5, 16, 0, 0)) + seed + encryptor.update(padded) + encryptor.finalize()


def event(name="audio_play_end", **params):
    return {"event": name, "params": params}


class QishuiLogDecodeTests(unittest.TestCase):
    def assert_rejected(self, body, code=None, **kwargs):
        result = decoder.summarize_app_log(body, **kwargs)
        self.assertFalse(result["ok"])
        self.assertEqual(result["events"], [])
        self.assertEqual(result["stats"], {})
        self.assertFalse(result["task_credit_verified"])
        if code is not None:
            self.assertEqual(result["error"], code)
        self.assertNotIn(PRIVATE, json.dumps(result))
        return result

    def test_verified_summary_has_only_public_fields_and_bounded_statistics(self):
        payload = {"header": {"identity": PRIVATE}, "key": PRIVATE, "iv": PRIVATE,
                   "event_v3": [
            event(group_id=TRACK, play_duration=100, play_session_id=PRIVATE, comment=PRIVATE, **{PRIVATE: PRIVATE}),
            event(group_id=TRACK, play_duration=200),
            event("tobsdk_livesdk_fansclub_task_card_show", task_type="11003", current_value=650),
            event(PRIVATE, group_id=PRIVATE),
        ]}
        result = decoder.summarize_app_log(synthetic_body(payload), known_track_ids=(TRACK,))
        self.assertTrue(result["ok"])
        self.assertTrue(result["historical"])
        self.assertFalse(result["task_credit_verified"])
        self.assertEqual(result["metric_units"], "as_reported")
        self.assertEqual(result["stats"]["event_count"], 4)
        self.assertEqual(result["stats"]["recognized_event_count"], 3)
        self.assertEqual(result["stats"]["ignored_event_count"], 1)
        audio = next(x for x in result["events"] if x["event"] == "audio_play_end")
        self.assertEqual(audio["public_track_id"], TRACK)
        self.assertEqual(audio["count"], 2)
        self.assertEqual(audio["metrics"]["play_duration"], {"count": 2, "min": 100, "max": 200})
        task = next(x for x in result["events"] if x["task_codes"])
        self.assertEqual(task["task_codes"], [11003])
        self.assertEqual(task["metrics"], {})
        self.assertIn("current_value", task["parameter_keys"])
        self.assertNotIn(PRIVATE, json.dumps(result))

    def test_ids_are_not_returned_without_a_public_track_allowlist(self):
        result = decoder.summarize_app_log(synthetic_body({"event_v3": [event(group_id=TRACK)]}))
        self.assertTrue(result["ok"])
        self.assertEqual(result["events"][0]["public_track_id"], "")
        self.assertNotIn(TRACK, json.dumps(result))

    def test_ambiguous_track_association_is_suppressed(self):
        result = decoder.summarize_app_log(
            synthetic_body({"event_v3": [event(group_id=TRACK, song_id=OTHER_TRACK)]}),
            known_track_ids=(TRACK, OTHER_TRACK))
        self.assertTrue(result["ok"])
        self.assertEqual(result["events"][0]["public_track_id"], "")
        self.assertEqual(result["stats"]["ambiguous_track_event_count"], 1)

    def test_invalid_track_allowlists_fail_closed(self):
        for value in (PRIVATE, None, (True,), (123,), ("１２３",), ("1" * 33,)):
            with self.subTest(kind=type(value).__name__):
                self.assert_rejected(synthetic_body(), "invalid_track_allowlist", known_track_ids=value)
        with patch.object(decoder, "MAX_PUBLIC_TRACK_IDS", 1):
            self.assert_rejected(synthetic_body(), "invalid_track_allowlist", known_track_ids=(TRACK, OTHER_TRACK))

    def test_non_bytes_inputs_are_rejected(self):
        for value in (None, PRIVATE, bytearray(b"tc"), memoryview(b"tc")):
            with self.subTest(kind=type(value).__name__):
                self.assert_rejected(value, "invalid_input")

    def test_encrypted_input_limit_is_enforced(self):
        body = synthetic_body()
        with patch.object(decoder, "MAX_ENCRYPTED_BYTES", len(body) - 1):
            self.assert_rejected(body, "input_limit")

    def test_wrapper_version_and_ciphertext_alignment_are_strict(self):
        body = synthetic_body()
        for invalid in (b"", body[:53], b"xx" + body[2:], body[:2] + bytes((6,)) + body[3:], body[:-1], body + b"x"):
            with self.subTest(length=len(invalid)):
                self.assert_rejected(invalid, "invalid_envelope")

    def test_complete_pkcs7_is_required(self):
        for mode in (True, "prefix"):
            with self.subTest(mode=mode):
                self.assert_rejected(synthetic_body(invalid_padding=mode), "padding_invalid")

    def test_sha512_digest_is_required_even_when_gzip_is_valid(self):
        self.assert_rejected(synthetic_body(digest=bytes(64)), "digest_invalid")

    def test_short_plaintext_does_not_bypass_digest_check(self):
        self.assert_rejected(synthetic_body(plaintext=b"short"), "digest_invalid")

    def test_invalid_gzip_is_rejected_after_a_valid_digest(self):
        self.assert_rejected(synthetic_body(compressed=b"not-gzip"), "gzip_invalid")

    def test_truncated_gzip_and_bad_crc_are_rejected(self):
        valid = gzip.compress(b'{"event_v3":[]}', mtime=0)
        for compressed in (valid[:-1], valid[:-8] + bytes((valid[-8] ^ 1,)) + valid[-7:]):
            with self.subTest(length=len(compressed)):
                self.assert_rejected(synthetic_body(compressed=compressed), "gzip_invalid")

    def test_gzip_trailing_data_and_additional_members_are_rejected(self):
        valid = gzip.compress(b'{"event_v3":[]}', mtime=0)
        for tail in (b"trailing", gzip.compress(b"second", mtime=0)):
            with self.subTest(length=len(tail)):
                self.assert_rejected(synthetic_body(compressed=valid + tail), "gzip_trailing_data")

    def test_decompression_limit_is_enforced_before_json_parsing(self):
        body = synthetic_body({"event_v3": [], "padding": "x" * 5000})
        with patch.object(decoder, "MAX_DECOMPRESSED_BYTES", 128):
            self.assert_rejected(body, "decompression_limit")

    def test_exact_decompression_limit_remains_valid(self):
        document = b'{"event_v3":[]}'
        with patch.object(decoder, "MAX_DECOMPRESSED_BYTES", len(document)):
            result = decoder.summarize_app_log(synthetic_body(json_bytes=document))
        self.assertTrue(result["ok"])
        self.assertEqual(result["stats"]["decoded_bytes"], len(document))

    def test_invalid_json_duplicate_keys_nonfinite_and_deep_json_fail(self):
        cases = [b"not-json", b'{"event_v3":[],"event_v3":[]}',
                 b'{"event_v3":[],"x":NaN}', b'{"event_v3":[],"x":1e999}',
                 b'{"event_v3":[],"x":' + b"[" * 1200 + b"0" + b"]" * 1200 + b"}"]
        for document in cases:
            with self.subTest(length=len(document)):
                self.assert_rejected(synthetic_body(json_bytes=document), "json_invalid")

    def test_invalid_utf8_and_non_object_event_shapes_fail(self):
        self.assert_rejected(synthetic_body(json_bytes=bytes((255,))), "invalid_payload")
        for payload in ([], {}, {"event_v3": {}}, {"event_v3": PRIVATE}):
            with self.subTest(kind=type(payload).__name__):
                self.assert_rejected(synthetic_body(payload), "invalid_payload")

    def test_json_depth_guard_ignores_brackets_inside_escaped_strings(self):
        payload = {"event_v3": [], "ignored": '[\\"' * 2000}
        self.assertTrue(decoder.summarize_app_log(synthetic_body(payload))["ok"])

    def test_serialized_params_are_parsed_and_private_values_are_not_returned(self):
        params = json.dumps({"group_id": TRACK, "play_duration": "12.5", "play_session_id": PRIVATE})
        result = decoder.summarize_app_log(synthetic_body({"event_v3": [{"event": "audio_over", "params": params}]}), known_track_ids=(TRACK,))
        self.assertTrue(result["ok"])
        self.assertEqual(result["events"][0]["metrics"]["play_duration"]["min"], 12.5)
        self.assertNotIn(PRIVATE, json.dumps(result))

    def test_bad_serialized_params_leave_no_partial_summary(self):
        for params in (PRIVATE, '{"duration":1,"duration":2}'):
            with self.subTest(length=len(params)):
                payload = {"event_v3": [event(duration=1), {"event": "audio_over", "params": params}]}
                self.assert_rejected(synthetic_body(payload), "json_invalid")

    def test_event_params_and_summary_limits_are_enforced(self):
        with patch.object(decoder, "MAX_EVENTS", 1):
            self.assert_rejected(synthetic_body({"event_v3": [event(), event()]}), "event_limit")
        with patch.object(decoder, "MAX_PARAMS_JSON_CHARS", 4):
            self.assert_rejected(synthetic_body({"event_v3": [{"event": "audio_over", "params": '{"x":0}'}]}), "params_limit")
        with patch.object(decoder, "MAX_SUMMARY_GROUPS", 1):
            self.assert_rejected(synthetic_body({"event_v3": [event(group_id=TRACK), event(group_id=OTHER_TRACK)]}),
                                 "summary_limit", known_track_ids=(TRACK, OTHER_TRACK))

    def test_unknown_names_invalid_items_and_invalid_params_are_counted_without_leaks(self):
        payload = {"event_v3": [None, PRIVATE, {"event": []}, event(PRIVATE), event(params=PRIVATE),
                                {"event": "audio_over", "params": []}]}
        result = decoder.summarize_app_log(synthetic_body(payload))
        self.assertTrue(result["ok"])
        self.assertEqual(result["stats"]["ignored_event_count"], 5)
        self.assertEqual(result["stats"]["recognized_event_count"], 1)
        self.assertNotIn(PRIVATE, json.dumps(result))

    def test_numeric_metrics_are_bounded_and_task_state_is_not_promoted(self):
        payload = {"event_v3": [event(duration=True, play_duration=-1, total_duration=10**15, task_id="601832",
                                     current_value=1200, task_status="complete"),
                                event("audio_session_sync_duration_tech", setter_duration_ms=2)]}
        result = decoder.summarize_app_log(synthetic_body(payload))
        self.assertTrue(result["ok"])
        audio = next(x for x in result["events"] if x["event"] == "audio_play_end")
        self.assertEqual(audio["metrics"], {})
        self.assertEqual(audio["task_codes"], [601832])
        self.assertFalse(result["task_credit_verified"])
        self.assertNotIn("complete", json.dumps(result))

    def test_cipher_dependency_failure_is_reported_without_partial_data(self):
        body = synthetic_body()
        with patch.dict(sys.modules, {"cryptography.hazmat.primitives.ciphers": None}):
            self.assert_rejected(body, "decoder_unavailable")


if __name__ == "__main__":
    unittest.main()
