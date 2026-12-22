"""Synthetic paired app_log entities only; no captured identities or traffic."""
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


KEY = b"0123456789abcdef0123456789abcdef"
IV = b"0123456789abcdef"
PRIVATE = "synthetic-private-receipt-do-not-return"
PUBLIC_FORMAT_CONSTANT = bytes((
    77, 212, 194, 230, 184, 49, 98, 9, 14, 82, 179, 199, 166, 115, 59, 164,
    28, 178, 70, 43, 130, 154, 181, 138, 25, 107, 57, 219, 87, 23, 117, 36,
    244, 155, 175, 127, 8, 232, 214, 141, 38, 167, 46, 55, 193, 169, 90, 47,
    31, 5, 165, 24, 146, 174, 242, 148, 151, 50, 182, 42, 56, 170, 221, 88,
))
BASE_KEYS = {"accepted", "historical", "source", "task_credit_verified", "error"}


def _encrypt(plaintext, key, iv, *, invalid_padding=None):
    if invalid_padding == "prefix" and len(plaintext) % 16 == 15:
        plaintext += b"x"
    count = 16 - len(plaintext) % 16
    padded = plaintext + bytes((count,)) * count
    if invalid_padding == "zero":
        padded = padded[:-1] + bytes((0,))
    elif invalid_padding == "oversize":
        padded = padded[:-1] + bytes((17,))
    elif invalid_padding == "prefix":
        padded = padded[:-2] + bytes((padded[-2] ^ 1, padded[-1]))
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _request(payload=None, *, json_bytes=None):
    if json_bytes is None:
        if payload is None:
            payload = {"key": KEY.decode(), "iv": IV.decode(), "event_v3": []}
        json_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    compressed = gzip.compress(json_bytes, mtime=0)
    plaintext = hashlib.sha512(compressed).digest() + compressed
    seed = bytes(range(32))
    material = hashlib.sha512(hashlib.sha512(seed).digest() + PUBLIC_FORMAT_CONSTANT).digest()
    return bytes((116, 99, 5, 16, 0, 0)) + seed + _encrypt(plaintext, material[:16], material[16:32])


def _response(payload=None, *, json_bytes=None, compressed=None, invalid_padding=None):
    if compressed is None:
        if json_bytes is None:
            if payload is None:
                payload = {"message": "success"}
            json_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        compressed = gzip.compress(json_bytes, mtime=0)
    return _encrypt(compressed, KEY, IV, invalid_padding=invalid_padding)


class QishuiLogResponseTests(unittest.TestCase):
    def assert_rejected(self, request, response, error):
        result = decoder.summarize_app_log_response(request, response)
        self.assertEqual(set(result), BASE_KEYS)
        self.assertIs(result["accepted"], False)
        self.assertIs(result["historical"], True)
        self.assertIs(result["task_credit_verified"], False)
        self.assertEqual(result["source"], "offline_capture")
        self.assertEqual(result["error"], error)
        self.assertNotIn(PRIVATE, json.dumps(result))
        self.assertNotIn(KEY.decode(), json.dumps(result))
        self.assertNotIn(IV.decode(), json.dumps(result))
        return result

    def test_valid_pair_returns_only_acceptance_and_integer_login_flags(self):
        response = _response({"magic_tag": PRIVATE, "message": "success",
                              "user_is_auth": 1, "user_is_login": 0,
                              "uid": PRIVATE, "server_time": 1234567890,
                              "key": KEY.decode(), "iv": IV.decode(), PRIVATE: PRIVATE})
        result = decoder.summarize_app_log_response(_request(), response)
        self.assertEqual(result, {"accepted": True, "historical": True,
                                  "source": "offline_capture", "task_credit_verified": False,
                                  "error": "", "user_is_auth": 1, "user_is_login": 0})
        rendered = json.dumps(result)
        for suppressed in (PRIVATE, KEY.decode(), IV.decode(), "1234567890", "uid", "server_time"):
            self.assertNotIn(suppressed, rendered)

    def test_minimal_receipt_has_no_invented_authentication_flags(self):
        result = decoder.summarize_app_log_response(_request(), _response())
        self.assertEqual(set(result), BASE_KEYS)
        self.assertTrue(result["accepted"])
        self.assertFalse(result["task_credit_verified"])

    def test_only_exact_integer_zero_or_one_flags_are_emitted(self):
        for value in (0, 1, None, True, False, 0.0, 1.0, "0", "1", -1, 2, [], {}):
            with self.subTest(value_type=type(value).__name__):
                result = decoder.summarize_app_log_response(
                    _request(), _response({"message": "success", "user_is_auth": value, "user_is_login": value}))
                self.assertTrue(result["accepted"])
                for name in ("user_is_auth", "user_is_login"):
                    if type(value) is int and value in (0, 1):
                        self.assertEqual(result[name], value)
                    else:
                        self.assertNotIn(name, result)

    def test_message_must_be_exact_success_and_failure_never_leaks_partial_flags(self):
        for message in (PRIVATE, "Success", "success ", ""):
            with self.subTest(message_length=len(message)):
                self.assert_rejected(_request(), _response({"message": message, "user_is_auth": 1}),
                                     "response_not_accepted")

    def test_non_bytes_inputs_are_rejected_for_either_entity(self):
        for value in (None, PRIVATE, bytearray(b"x"), memoryview(b"x"), 1):
            with self.subTest(value_type=type(value).__name__):
                self.assert_rejected(value, _response(), "invalid_input")
                self.assert_rejected(_request(), value, "invalid_input")

    def test_both_encrypted_input_limits_are_checked(self):
        request, response = _request(), _response()
        with patch.object(decoder, "MAX_ENCRYPTED_BYTES", len(request) - 1):
            self.assert_rejected(request, response, "input_limit")
        with patch.object(decoder, "MAX_ENCRYPTED_BYTES", len(request)):
            self.assert_rejected(request, b"x" * (len(request) + 1), "input_limit")
        with patch.object(decoder, "MAX_ENCRYPTED_BYTES", max(len(request), len(response))):
            self.assertTrue(decoder.summarize_app_log_response(request, response)["accepted"])

    def test_response_must_be_nonempty_and_block_aligned(self):
        response = _response()
        for value in (b"", b"x", response[:-1], response + b"x", b"HTTP/1.1 200 OK"):
            with self.subTest(length=len(value)):
                self.assert_rejected(_request(), value, "invalid_response_envelope")

    def test_request_envelope_is_verified_before_using_its_key(self):
        request = _request()
        for value in (b"", request[:-1], b"xx" + request[2:]):
            with self.subTest(length=len(value)):
                self.assert_rejected(value, _response(), "invalid_envelope")

    def test_request_must_contain_exact_ascii_key_and_iv_lengths(self):
        invalid = [None, 1, True, [], {}, "", "x" * 15, "x" * 17, "x" * 31, "x" * 33]
        for field in ("key", "iv"):
            for value in invalid + (["é" * 32] if field == "key" else ["é" * 16]):
                payload = {"key": KEY.decode(), "iv": IV.decode(), field: value}
                with self.subTest(field=field, value_type=type(value).__name__):
                    self.assert_rejected(_request(payload), _response(), "response_key_invalid")
            payload = {"key": KEY.decode(), "iv": IV.decode()}
            del payload[field]
            self.assert_rejected(_request(payload), _response(), "response_key_invalid")

    def test_request_root_must_be_an_object(self):
        for document in (b"[]", b"null", b"1", b'"value"'):
            with self.subTest(document_length=len(document)):
                self.assert_rejected(_request(json_bytes=document), _response(), "invalid_payload")

    def test_full_pkcs7_padding_is_required(self):
        for mode in ("zero", "oversize", "prefix"):
            with self.subTest(mode=mode):
                self.assert_rejected(_request(), _response(invalid_padding=mode), "padding_invalid")

    def test_gzip_signature_crc_and_complete_eof_are_required(self):
        valid = gzip.compress(b'{"message":"success"}', mtime=0)
        invalid = (b"not-gzip", b"", valid[:-1], valid[:-8] + bytes((valid[-8] ^ 1,)) + valid[-7:])
        for compressed in invalid:
            with self.subTest(compressed_length=len(compressed)):
                self.assert_rejected(_request(), _response(compressed=compressed), "gzip_invalid")

    def test_gzip_trailing_bytes_and_concatenated_members_are_rejected(self):
        valid = gzip.compress(b'{"message":"success"}', mtime=0)
        for tail in (b"trailing", gzip.compress(b"second", mtime=0)):
            with self.subTest(tail_length=len(tail)):
                self.assert_rejected(_request(), _response(compressed=valid + tail), "gzip_trailing_data")

    def test_response_decompression_limit_precedes_json_parsing(self):
        request = _request()
        response = _response({"message": "success", "ignored": "x" * 10000})
        with patch.object(decoder, "MAX_DECOMPRESSED_BYTES", 128):
            self.assert_rejected(request, response, "decompression_limit")

    def test_exact_decompression_limit_is_valid(self):
        document = json.dumps({"message": "success", "ignored": "x" * 200}).encode()
        with patch.object(decoder, "MAX_DECOMPRESSED_BYTES", len(document)):
            self.assertTrue(decoder.summarize_app_log_response(
                _request(), _response(json_bytes=document))["accepted"])

    def test_invalid_duplicate_nonfinite_trailing_and_deep_json_are_rejected(self):
        documents = [b"not-json", b'{"message":"success","message":"success"}',
                     b'{"message":"success","ignored":{"x":1,"x":2}}',
                     b'{"message":"success","ignored":NaN}',
                     b'{"message":"success","ignored":1e999}',
                     b'{"message":"success"} {}',
                     b'{"message":"success","ignored":' + b"[" * 1200 + b"0" + b"]" * 1200 + b"}"]
        for document in documents:
            with self.subTest(document_length=len(document)):
                self.assert_rejected(_request(), _response(json_bytes=document), "json_invalid")

    def test_invalid_utf8_is_rejected(self):
        self.assert_rejected(_request(), _response(json_bytes=b"\xff"), "invalid_payload")

    def test_response_root_and_message_types_are_strict(self):
        documents = [b"[]", b"null", b"1", b'"success"', b"{}", b'{"message":null}',
                     b'{"message":1}', b'{"message":true}', b'{"message":[]}']
        for document in documents:
            with self.subTest(document_length=len(document)):
                self.assert_rejected(_request(), _response(json_bytes=document), "invalid_payload")

    def test_depth_guard_ignores_brackets_inside_escaped_strings(self):
        response = _response({"message": "success", "ignored": '[\\"' * 2000})
        self.assertTrue(decoder.summarize_app_log_response(_request(), response)["accepted"])

    def test_request_json_has_the_existing_strict_validation(self):
        request = _request(json_bytes=b'{"key":"x","key":"y"}')
        self.assert_rejected(request, _response(), "json_invalid")

    def test_decoder_dependency_failure_is_safe(self):
        request, response = _request(), _response()
        with patch.dict(sys.modules, {"cryptography.hazmat.primitives.ciphers": None}):
            self.assert_rejected(request, response, "decoder_unavailable")


if __name__ == "__main__":
    unittest.main()
