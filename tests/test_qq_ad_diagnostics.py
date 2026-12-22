"""Offline checks against leaking proofs or mistaking load data for a reward."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks.ad_diagnostics import MAX_RESPONSE_BYTES, project_ad_load_response


def project(value, status=200):
    return project_ad_load_response(json.dumps(value).encode(), status)


class AdLoadProjectionTests(unittest.TestCase):
    def test_ad_data_and_proof_never_confirm_a_reward_or_escape_projection(self):
        private = "synthetic-private-proof-not-for-output"
        result = project({"ret": 0, "msg": private, "uin": private,
                          "cookie": private, private: private,
                          "rpt_msg_pos_ad_info": [{"rpt_msg_ad_info": [
                              {"base": {"verify_str": private}, "click_url": private}]}]})
        self.assertEqual(result["ad_count"], 1)
        self.assertTrue(result["verify_str_present"])
        self.assertFalse(result["reward_verified"])
        encoded = json.dumps(result)
        self.assertNotIn(private, encoded)
        self.assertNotIn("click_url", encoded)
        self.assertNotIn("load_success", encoded)

    def test_missing_null_and_wrong_positions_are_not_empty_lists(self):
        for payload, expected in (({}, "missing"), ({"rpt_msg_pos_ad_info": None}, "null"),
                                  ({"rpt_msg_pos_ad_info": {}}, "object")):
            with self.subTest(expected=expected):
                result = project(payload)
                self.assertEqual(result["positions_type"], expected)
                self.assertIsNone(result["ad_count"])
                self.assertFalse(result["ad_structure_complete"])

    def test_actual_empty_arrays_are_zero_and_do_not_confirm_rewards(self):
        for positions in ([], [{"rpt_msg_ad_info": []}]):
            result = project({"ret": 0, "rpt_msg_pos_ad_info": positions})
            self.assertEqual(result["ad_count"], 0)
            self.assertTrue(result["ad_structure_complete"])
            self.assertFalse(result["reward_verified"])

    def test_malformed_entries_do_not_become_zero_ads(self):
        for positions in ([None], [{}], [{"rpt_msg_ad_info": None}],
                          [{"rpt_msg_ad_info": {}}], [{"rpt_msg_ad_info": [True]}]):
            result = project({"rpt_msg_pos_ad_info": positions})
            self.assertIsNone(result["ad_count"])
            self.assertFalse(result["ad_structure_complete"])

    def test_status_types_are_retained_without_coercing_private_or_boolean_values(self):
        for value in (None, True, 0.0, "token-private", " 0", "00", 2**31):
            with self.subTest(value=value):
                result = project({"ret": value})["status_fields"]["ret"]
                self.assertNotIn("numeric_value", result)
        self.assertEqual(project({"ret": "-12"})["status_fields"]["ret"],
                         {"type": "string", "numeric_value": -12})
        self.assertEqual(project({"ret": 0})["status_fields"]["ret"],
                         {"type": "integer", "numeric_value": 0})
        self.assertEqual(project({"ret": {"private": "secret"}})["status_fields"]["ret"],
                         {"type": "object"})

    def test_invalid_oversized_and_ambiguous_json_fail_without_raw_content(self):
        for raw in (b'not-json-private', b'{"ret":0,"ret":1}', b'{"ret":NaN}',
                    b'{"msg":"private"' + b' ' * MAX_RESPONSE_BYTES):
            result = project_ad_load_response(raw, 200)
            self.assertFalse(result["json_object"])
            self.assertIn("parse_error", result)
            self.assertNotIn("private", json.dumps(result))
            self.assertFalse(result["reward_verified"])

    def test_proof_must_be_a_nonblank_string(self):
        for value in (None, 1, True, [], {}, "", "  "):
            result = project({"rpt_msg_pos_ad_info": [{"rpt_msg_ad_info": [
                {"base": {"verify_str": value}}]}]})
            self.assertFalse(result["verify_str_present"])

    def test_overflowing_json_numbers_are_rejected_at_any_depth(self):
        for raw in (b'{"ret":1e999,"msg":"synthetic-private-number","rpt_msg_pos_ad_info":[]}',
                    b'{"ret":-1e999,"rpt_msg_pos_ad_info":[]}',
                    b'{"metadata":{"value":1e999},"rpt_msg_pos_ad_info":[]}'):
            with self.subTest(raw=raw):
                result = project_ad_load_response(raw, 200)
                self.assertFalse(result["json_object"])
                self.assertEqual(result["parse_error"], "invalid_json")
                self.assertFalse(result["reward_verified"])
                self.assertNotIn("ad_count", result)
                self.assertNotIn("synthetic-private-number", json.dumps(result))
        for raw in (b'{"ret":1e308,"rpt_msg_pos_ad_info":[]}',
                    b'{"ret":1e-9999,"rpt_msg_pos_ad_info":[]}'):
            finite = project_ad_load_response(raw, 200)
            self.assertTrue(finite["json_object"])
            self.assertEqual(finite["status_fields"]["ret"], {"type": "number"})
            self.assertFalse(finite["reward_verified"])

    def test_response_encoding_must_be_strict_utf8(self):
        payload = json.dumps({"msg": "测试文本", "rpt_msg_pos_ad_info": []},
                             ensure_ascii=False)
        for raw in (payload.encode("utf-16"), payload.encode("utf-32"),
                    b'{"msg":"\xff","rpt_msg_pos_ad_info":[]}'):
            with self.subTest(raw=raw):
                result = project_ad_load_response(raw, 200)
                self.assertFalse(result["json_object"])
                self.assertEqual(result["parse_error"], "invalid_json")
                self.assertFalse(result["reward_verified"])
        for raw in (payload.encode("utf-8"), payload.encode("utf-8-sig")):
            valid = project_ad_load_response(raw, 200)
            self.assertTrue(valid["json_object"])
            self.assertEqual(valid["message"], {"type": "string", "length": 4})
            self.assertNotIn("测试文本", json.dumps(valid, ensure_ascii=False))

    def test_http_error_is_not_reinterpreted_from_a_success_looking_body(self):
        result = project({"ret": 0, "rpt_msg_pos_ad_info": []}, status=403)
        self.assertEqual(result["http_status"], 403)
        self.assertFalse(result["reward_verified"])


if __name__ == "__main__":
    unittest.main()
